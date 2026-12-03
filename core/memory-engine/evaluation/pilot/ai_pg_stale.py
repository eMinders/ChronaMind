"""Bounded offline PostgreSQL follow-up. Run through scripts/run_ai_pg_stale.sh."""

import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from custom_memory_engine.api.runtime import DbTargets
from evaluation.harness.config import canonical_json
from evaluation.pilot.semantic_adapters import Trace, score_user_trace
from evaluation.pilot.w5_gate_analysis import NOISE
from evaluation.pilot.w5_prospective_generator import generate_u_edition
from evaluation.pilot.w5_publisher import PublisherConfig, execute
from evaluation.pilot.w5_sealed_scorer import ULabels
from evaluation.pilot.w5_user_publisher import PublicUsers
from tests.integration.schema import engine_database
from tests.integration.test_api_wiring_lifecycle_db import caller, world

EDITION = "ai-pg-stale-v1"
USERS = ("u000", "u001")
POLICIES = ("u-public-v1", "u-public-v2")


def observed_trace(user, noise, rows: Any) -> Trace:
    fields = {
        name: [dict(time=20 + i, **rows[i]) for i in range(offset, 60, 3)]
        for offset, name in enumerate(("choices", "recommendations", "support"))
    }
    return Trace.model_validate_json(
        canonical_json(
            dict(user_id=user, noise=noise, arm="P-10", **fields, **rows[60], reflection_rederived=rows[61:])
        )
    )


async def experiment(directory: Path) -> bool:
    deadline = datetime.now(UTC) + timedelta(minutes=30)
    cohort = generate_u_edition(EDITION, seed=0, n_users=8, salt=bytes(32), observer_allowed_signers_sha256="0" * 64)
    public = PublicUsers.model_validate_json(cohort.public_bytes)
    cases = [case for case in public.conditions if case.cluster in USERS]
    if [(case.cluster, case.noise) for case in cases] != [(user, noise) for user in USERS for noise in NOISE]:
        raise ValueError("incomplete_study_roster")
    traces = []
    async with engine_database() as database, world(database) as (_, engine, schema):
        assert isinstance(engine.resolver, DbTargets)
        role = engine.resolver.runtime.role
        methods = {}
        for key in ("option", "form", "probe"):
            digest = sha256(key.encode()).hexdigest()
            mid = await engine.call(
                caller("alice", admin=True),
                "register_method",
                dict(name=key, version="1", params_schema_hash=digest, idempotency_key=key),
            )
            methods[key] = dict(id=str(mid), version="1", params_hash=digest)
        connection = dict(
            conninfo=database[0].database_url.get_secret_value(), autocommit=True, options=f"-c role={role}"
        )
        db = dict(host="db.invalid", port=5432, database="engine", login="engine_login")
        for case in cases:
            for policy in POLICIES:
                identity = dict(user=case.cluster, regime=case.noise, policy=policy)
                # A wall-clock interruption can occur before scoring. Leave the completed prefix visible.
                print(json.dumps({**identity, "phase": "starting"}), file=sys.stderr, flush=True)
                config = PublisherConfig.model_validate(
                    dict(
                        version=1,
                        edition=EDITION,
                        adapter=policy,
                        custody_authority="https://custody.invalid/",
                        custody=dict(db, database="custody", login="publisher"),
                        engine=db,
                        engine_schema=schema,
                        engine_role=role,
                        provider="frozen",
                        endpoints=("https://provider.invalid/",),
                        ca_sha256="0" * 64,
                        queue_directory=str(directory),
                        roster=USERS,
                        methods=methods,
                        max_public_calls_per_arm=1200,
                        max_seconds_per_arm=120,
                        max_provider_calls=0,
                    )
                )
                try:
                    rows = await execute(
                        config,
                        connection,
                        sha256(policy.encode()).hexdigest(),
                        case,
                        "P-10",
                        directory,
                        closes_at=deadline,
                    )
                    traces.append((identity, observed_trace(case.cluster, case.noise, rows)))
                except Exception as exc:
                    identity["failure"] = type(exc).__name__
                    traces.append((identity, None))
                print(json.dumps({**identity, "phase": "finished"}), file=sys.stderr, flush=True)
    gold = {(g.user_id, g.noise): g for g in ULabels.model_validate_json(cohort.sealed_bytes).conditions}
    complete = True
    for identity, trace in traces:
        if trace is not None:
            try:
                counts, metrics = score_user_trace(trace, gold[trace.user_id, trace.noise])
                identity.update(
                    forms=counts.form_exposures,
                    recommendations=sum(r.personalized for r in trace.recommendations),
                    support=sum(s.personalized for s in trace.support),
                    form_correct=counts.form_correct,
                    form_scheduled=counts.form_scheduled,
                    UM4=metrics["UM4"],
                )
            except Exception as exc:
                identity["scoring_failure"] = type(exc).__name__
        print(json.dumps(identity, sort_keys=True), flush=True)
        if trace is None or "scoring_failure" in identity:
            complete = False
    return complete


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        sys.exit(0 if asyncio.run(experiment(Path(tmp))) else 1)

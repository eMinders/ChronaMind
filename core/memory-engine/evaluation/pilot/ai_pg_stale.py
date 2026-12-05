"""Bounded offline PostgreSQL follow-up. Run through scripts/run_ai_pg_stale.sh."""

import asyncio
import json
import os
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from hashlib import sha256
from itertools import product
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


def record(journal: Path, cell: dict) -> None:
    """Atomically replace one cell, keeping the last complete record across interruption."""
    path = journal / f"{cell['user']}-{cell['regime']}-{cell['policy']}.json"
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as stream:
        json.dump(cell, stream, sort_keys=True, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def planned_cells() -> Iterator[dict[str, str]]:
    for user, regime, policy in product(USERS, NOISE, POLICIES):
        yield dict(user=user, regime=regime, policy=policy)


def initialize(journal: Path) -> None:
    journal.mkdir(mode=0o700)
    (journal / "predictions").mkdir(mode=0o700)
    for identity in planned_cells():
        record(journal, dict(identity, status="pending", attempted=False))


def cohort_for_replay():
    return generate_u_edition(EDITION, seed=0, n_users=8, salt=bytes(32), observer_allowed_signers_sha256="0" * 64)


def trace_path(journal: Path, identity: dict) -> Path:
    return journal / "predictions" / f"{identity['user']}-{identity['regime']}-{identity['policy']}.json"


def report(journal: Path) -> bool:
    # Score only after publication has finished or the timed publisher has stopped.
    # The private replay inputs here are exclusively the study's deterministic invented fixtures.
    gold = None
    cells = []
    rates = {}
    for identity in planned_cells():
        path = journal / f"{identity['user']}-{identity['regime']}-{identity['policy']}.json"
        try:
            cell = json.loads(path.read_text())
            if any(cell[key] != value for key, value in identity.items()):
                raise ValueError
            if cell["status"] == "predicted":
                raw = trace_path(journal, identity).read_bytes()
                if sha256(raw).hexdigest() != cell["trace_sha256"]:
                    raise ValueError("prediction_digest_mismatch")
                trace = Trace.model_validate_json(raw)
                if gold is None:
                    labels = ULabels.model_validate_json(cohort_for_replay().sealed_bytes)
                    gold = {(g.user_id, g.noise): g for g in labels.conditions}
                counts, metrics = score_user_trace(trace, gold[identity["user"], identity["regime"]])
                cell.update(
                    status="observed",
                    forms=counts.form_exposures,
                    recommendations=sum(r.personalized for r in trace.recommendations),
                    support=sum(s.personalized for s in trace.support),
                    form_correct=counts.form_correct,
                    form_scheduled=counts.form_scheduled,
                    UM4=metrics["UM4"],
                )
            if cell["status"] == "pending":
                cell.update(status="failed", failure="interrupted" if cell["attempted"] else "unattempted")
            elif cell["status"] == "observed":
                metric = cell["UM4"]
                stale, actions = metric["numerator"], metric["denominator"]
                if type(stale) is not int or type(actions) is not int or not 0 <= stale <= actions:
                    raise ValueError
                if actions and metric["value"] is not None:
                    rates[identity["user"], identity["regime"], identity["policy"]] = Fraction(stale, actions)
            elif cell["status"] != "failed":
                raise ValueError
        except (OSError, KeyError, ValueError, TypeError):
            cell = dict(identity, status="failed", failure="missing_or_invalid_cell")
        record(journal, cell)
        cells.append(cell)
    regimes = {}
    for regime in NOISE:
        try:
            differences = [rates[u, regime, POLICIES[1]] - rates[u, regime, POLICIES[0]] for u in USERS]
        except KeyError:
            regimes[regime] = dict(mean_paired_difference=None, direction="inconclusive")
            continue
        mean = sum(differences, Fraction()) / len(USERS)
        regimes[regime] = dict(
            mean_paired_difference=str(mean), direction="lower" if mean < 0 else "higher" if mean else "tied"
        )
    directions = {regime: result["direction"] for regime, result in regimes.items()}
    complete = "inconclusive" not in directions.values()
    summary = dict(
        regimes=regimes,
        direction_holds=(directions["change"] == "lower" and "higher" not in directions.values())
        if complete
        else None,
        every_regime_strictly_improves=all(d == "lower" for d in directions.values()) if complete else None,
    )
    print(json.dumps(summary, sort_keys=True), flush=True)
    for cell in cells:
        print(json.dumps(cell, sort_keys=True), flush=True)
    return complete


async def run_cells(directory: Path, journal: Path) -> None:
    deadline = datetime.now(UTC) + timedelta(minutes=30)
    cohort = cohort_for_replay()
    public = PublicUsers.model_validate_json(cohort.public_bytes)
    cases = [case for case in public.conditions if case.cluster in USERS]
    if [(case.cluster, case.noise) for case in cases] != [(user, noise) for user in USERS for noise in NOISE]:
        raise ValueError("incomplete_study_roster")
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
                record(journal, dict(identity, status="pending", attempted=True))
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
                    trace = observed_trace(case.cluster, case.noise, rows)
                    raw = canonical_json(trace.model_dump(mode="json"))
                    with trace_path(journal, identity).open("xb") as stream:
                        stream.write(raw)
                        stream.flush()
                        os.fsync(stream.fileno())
                    cell = dict(identity, status="predicted", trace_sha256=sha256(raw).hexdigest())
                except Exception as exc:
                    cell = dict(identity, status="failed", failure=type(exc).__name__)
                record(journal, cell)


async def experiment(directory: Path) -> bool:
    journal = directory / "cells"
    initialize(journal)
    try:
        await run_cells(directory, journal)
    finally:
        complete = report(journal)
    return complete


if __name__ == "__main__":
    if len(sys.argv) == 1:
        with TemporaryDirectory() as tmp:
            sys.exit(0 if asyncio.run(experiment(Path(tmp))) else 1)
    command, location = sys.argv[1:]
    journal = Path(location)
    if command == "--init":
        initialize(journal)
    elif command == "--report":
        sys.exit(0 if report(journal) else 1)
    elif command == "--run":
        with TemporaryDirectory() as tmp:
            asyncio.run(run_cells(Path(tmp), journal))
    else:
        raise SystemExit("unknown command")

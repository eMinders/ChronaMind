"""Execute one frozen policy batch of the paired W5 study in a disposable database."""

import asyncio
import json
import random
import sys
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from custom_memory_engine.api.runtime import DbTargets
from evaluation.harness.config import canonical_json
from evaluation.pilot.ai_pg_stale import observed_trace
from evaluation.pilot.semantic_adapters import Gold, Trace, score_user_trace
from evaluation.pilot.w5_gate_analysis import NOISE
from evaluation.pilot.w5_prospective_generator import _sample_change_turns, generate_u_edition
from evaluation.pilot.w5_publisher import PublisherConfig, execute
from evaluation.pilot.w5_sealed_scorer import ULabels
from evaluation.pilot.w5_user_publisher import Condition, PublicUsers
from tests.integration.schema import engine_database
from tests.integration.test_api_wiring_lifecycle_db import caller, world

SEEDS = (271, 811)
USERS = ("u002", "u003")
BATCHES = {"baseline": ("u-public-v1", "u-public-v2"), "candidate": ("u-public-v3",)}


def public_schedule(case: Condition, seed: int) -> tuple[Condition, list[int]]:
    if case.noise == "change":
        return case, sorted(_sample_change_turns(f"ai-pg-paired-{seed}", seed, case.cluster))
    if case.noise == "consistent":
        return case, []
    order = list(range(40))
    random.Random(f"ai-pg-violation-{seed}-{case.cluster}").shuffle(order)
    turns = tuple(
        event.model_copy(update={"text": case.turns[i].text}) for event, i in zip(case.turns, order, strict=True)
    )
    return case.model_copy(update={"turns": turns}), [t for t, i in enumerate(order) if i in {3, 11, 24, 33}]


def measures(trace: Trace, gold: Gold, schedule: list[int]) -> dict:
    counts, _ = score_user_trace(trace, gold)
    phases = {key: [0, 0] for key in ("0", "1", "2+")}
    if trace.noise == "change":
        for turn, choice in enumerate(trace.choices, 20):
            prior = [s for s in schedule if s < turn]
            key = "0" if not prior else ("1" if prior[-1] == turn - 1 else "2+")
            phases[key][1] += choice.personalized
            phases[key][0] += choice.personalized and choice.action in gold.stale_options[choice.time]
        assert sum(v[0] for v in phases.values()) == counts.stale_actions
        assert sum(v[1] for v in phases.values()) == counts.form_exposures
    return dict(
        scheduled=[counts.form_scheduled, counts.recommendation_scheduled, counts.support_scheduled],
        personalized=[
            counts.form_exposures,
            sum(r.personalized for r in trace.recommendations),
            sum(s.personalized for s in trace.support),
        ],
        correct=[counts.form_correct, counts.accepted, counts.support_correct],
        um4=[counts.stale_actions, counts.personalizing_actions],
        change_form_phase=phases if trace.noise == "change" else None,
    )


async def experiment(batch: str, directory: Path, output: Path) -> bool:
    deadline = datetime.now(UTC) + timedelta(minutes=60)
    records = []
    sealed = {}
    with output.open("x", encoding="utf8") as result, TemporaryDirectory(dir=directory) as queues:
        async with engine_database() as database, world(database) as (_, engine, schema):
            assert isinstance(engine.resolver, DbTargets)
            role = engine.resolver.runtime.role
            methods = {}
            for name in ("option", "form", "probe"):
                digest = sha256(name.encode()).hexdigest()
                mid = await engine.call(
                    caller("alice", admin=True),
                    "register_method",
                    dict(name=name, version="1", params_schema_hash=digest, idempotency_key=name),
                )
                methods[name] = dict(id=str(mid), version="1", params_hash=digest)
            db = dict(host="db.invalid", port=5432, database="engine", login="engine_login")
            connection = dict(
                conninfo=database[0].database_url.get_secret_value(), autocommit=True, options=f"-c role={role}"
            )
            for seed in SEEDS:
                edition = f"ai-pg-paired-{seed}"
                cohort = generate_u_edition(
                    edition, seed=seed, n_users=8, salt=bytes(32), observer_allowed_signers_sha256="0" * 64
                )
                sealed[seed] = cohort.sealed_bytes
                public = PublicUsers.model_validate_json(cohort.public_bytes)
                cases = [case for case in public.conditions if case.cluster in USERS]
                assert [(c.cluster, c.noise) for c in cases] == [(u, n) for u in USERS for n in NOISE]
                for source in cases:
                    case, schedule = public_schedule(source, seed)
                    digest = sha256(canonical_json(case.model_dump(mode="json"))).hexdigest()
                    for policy in BATCHES[batch]:
                        record = dict(
                            seed=seed,
                            user=case.cluster,
                            noise=case.noise,
                            policy=policy,
                            condition_sha256=digest,
                            observation_turns=schedule,
                        )
                        print(seed, case.cluster, case.noise, policy, file=sys.stderr, flush=True)
                        trace = None
                        try:
                            config = PublisherConfig.model_validate(
                                dict(
                                    version=1,
                                    edition=edition,
                                    adapter=policy,
                                    custody_authority="https://custody.invalid/",
                                    custody=dict(db, database="custody", login="publisher"),
                                    engine=db,
                                    engine_schema=schema,
                                    engine_role=role,
                                    provider="frozen",
                                    endpoints=("https://provider.invalid/",),
                                    ca_sha256="0" * 64,
                                    queue_directory=queues,
                                    roster=USERS,
                                    methods=methods,
                                    max_public_calls_per_arm=1200,
                                    max_seconds_per_arm=120,
                                    max_provider_calls=0,
                                )
                            )
                            package = sha256(canonical_json([edition, policy])).hexdigest()
                            rows = await execute(
                                config, connection, package, case, "P-10", Path(queues), closes_at=deadline
                            )
                            trace = observed_trace(case.cluster, case.noise, rows)
                        except Exception as exc:
                            record["failure"] = type(exc).__name__
                        records.append((record, trace))
        labels = {
            (seed, g.user_id, g.noise): g
            for seed, data in sealed.items()
            for g in ULabels.model_validate_json(data).conditions
        }
        for record, trace in records:
            if trace is not None:
                try:
                    record.update(
                        measures(
                            trace, labels[record["seed"], trace.user_id, trace.noise], record["observation_turns"]
                        )
                    )
                except Exception as exc:
                    record["failure"] = type(exc).__name__
            print(json.dumps(record, sort_keys=True, separators=(",", ":")), file=result, flush=True)
    return all("failure" not in record for record, _ in records)


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        sys.exit(0 if asyncio.run(experiment(sys.argv[1], Path(tmp), Path(sys.argv[2]))) else 1)

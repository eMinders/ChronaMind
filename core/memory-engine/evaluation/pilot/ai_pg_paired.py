"""Execute one frozen policy batch of the paired W5 study in a disposable database."""

import asyncio
import fcntl
import json
import os
import random
import sys
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from itertools import product
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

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
        if [sum(v[i] for v in phases.values()) for i in range(2)] != [counts.stale_actions, counts.form_exposures]:
            raise ValueError("invalid_phase_totals")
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


def planned(batch: str) -> list[dict]:
    # reports/w5/ai_pg_paired_plan.md, frozen in 00af1b5.
    return [dict(seed=s, user=u, noise=n, policy=p) for s, u, n, p in product(SEEDS, USERS, NOISE, BATCHES[batch])]


def store(path: Path, raw: bytes) -> None:
    """Commit a complete private file once, including its directory entry."""
    with NamedTemporaryFile(dir=path.parent) as staging:
        staging.write(raw)
        staging.flush()
        os.fsync(staging.fileno())
        os.link(staging.name, path)
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def initialize(batch: str, output: Path) -> Path:
    if os.path.lexists(output):
        raise FileExistsError(output)
    identities = planned(batch)
    journal = output.with_name(output.name + ".journal")
    journal.mkdir(mode=0o700)
    store(journal / "manifest", canonical_json(identities))
    return journal


@contextmanager
def exclusive(batch: str, journal: Path):
    with (journal / "manifest").open("rb") as manifest:
        fcntl.flock(manifest, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if manifest.read() != canonical_json(planned(batch)):
            raise ValueError("journal_plan_mismatch")
        yield


def cohort_for(seed: int):
    return generate_u_edition(
        f"ai-pg-paired-{seed}", seed=seed, n_users=8, salt=bytes(32), observer_allowed_signers_sha256="0" * 64
    )


def prefix(identity: dict) -> str:
    return "{seed}-{user}-{noise}-{policy}".format(**identity)


def save_observation(journal: Path, cell: dict, trace: Trace) -> None:
    raw = canonical_json(trace.model_dump(mode="json"))
    envelope = dict(input=cell, trace=raw.decode(), trace_sha256=sha256(raw).hexdigest())
    store(journal / (prefix(cell) + ".trace"), canonical_json(envelope))


async def observe(batch: str, journal: Path) -> None:
    deadline = datetime.now(UTC) + timedelta(minutes=60)
    with exclusive(batch, journal), TemporaryDirectory(dir=journal) as queues:
        if (journal / "closed").exists():
            raise ValueError("batch_closed")
        store(journal / "started", b"")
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
                cohort = cohort_for(seed)
                public = PublicUsers.model_validate_json(cohort.public_bytes)
                cases = [case for case in public.conditions if case.cluster in USERS]
                if [(c.cluster, c.noise) for c in cases] != list(product(USERS, NOISE)):
                    raise ValueError("public_roster_mismatch")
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
                        store(journal / (prefix(record) + ".attempt"), canonical_json(record))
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
                            store(journal / (prefix(record) + ".failure"), type(exc).__name__.encode())
                        else:
                            save_observation(journal, record, trace)


def score_observation(journal: Path, cell: dict, gold: Gold) -> dict:
    base = journal / prefix(cell)
    attempt = base.with_suffix(".attempt")
    if not attempt.exists():
        return dict(failure="missing_unattempted")
    if attempt.read_bytes() != canonical_json(cell):
        return dict(failure="input_mismatch")
    failure = base.with_suffix(".failure")
    if failure.exists():
        return dict(failure=failure.read_text())
    prediction = base.with_suffix(".trace")
    if not prediction.exists():
        return dict(failure="missing_interrupted")
    envelope = json.loads(prediction.read_bytes())
    if envelope["input"] != cell:
        return dict(failure="trace_input_mismatch")
    raw = envelope["trace"].encode()
    digest = sha256(raw).hexdigest()
    if envelope["trace_sha256"] != digest:
        return dict(failure="trace_digest_mismatch")
    result = dict(trace_sha256=digest)
    try:
        trace = Trace.model_validate_json(raw)
        if trace.arm != "P-10":
            return dict(result, failure="wrong_arm")
        scores = measures(trace, gold, cell["observation_turns"])
        result.update(scores)
        if not scores["um4"][1] or not scores["personalized"][0]:
            result["failure"] = "undefined_exposure"
    except Exception as exc:
        result["failure"] = type(exc).__name__
    return result


def finalize(batch: str, journal: Path, output: Path) -> bool:
    with exclusive(batch, journal):
        if os.path.lexists(output):
            raise FileExistsError(output)
        if not (journal / "closed").exists():
            store(journal / "closed", b"")
        rows = []
        success = True
        for seed in SEEDS:
            cohort = cohort_for(seed)
            labels = {(g.user_id, g.noise): g for g in ULabels.model_validate_json(cohort.sealed_bytes).conditions}
            public = PublicUsers.model_validate_json(cohort.public_bytes)
            cases = {(c.cluster, c.noise): c for c in public.conditions}
            for cell in planned(batch):
                if cell["seed"] != seed:
                    continue
                key = cell["user"], cell["noise"]
                case, schedule = public_schedule(cases[key], seed)
                cell.update(
                    condition_sha256=sha256(canonical_json(case.model_dump(mode="json"))).hexdigest(),
                    observation_turns=schedule,
                )
                try:
                    cell.update(score_observation(journal, cell, labels[key]))
                except Exception as exc:
                    cell["failure"] = type(exc).__name__
                rows.append(canonical_json(cell))
                success &= "failure" not in cell
        store(output, b"".join(rows))
        return success


def main(args: list[str]) -> bool:
    if len(args) == 2:
        batch, name = args
        output = Path(name)
        journal = initialize(batch, output)
        try:
            asyncio.run(observe(batch, journal))
        finally:
            complete = finalize(batch, journal, output)
        return complete
    phase, batch, name = args
    output = Path(name)
    journal = output.with_name(output.name + ".journal")
    if phase == "init":
        initialize(batch, output)
    elif phase == "publish":
        asyncio.run(observe(batch, journal))
    elif phase == "finalize":
        return finalize(batch, journal, output)
    else:
        raise ValueError("unknown_phase")
    return True


if __name__ == "__main__":
    sys.exit(0 if main(sys.argv[1:]) else 1)

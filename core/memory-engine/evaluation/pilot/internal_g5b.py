"""Offline internal G5b assessment. Invoke scripts/run_internal_g5b.sh."""

import asyncio
import fcntl
import gzip
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any

from custom_memory_engine.api.runtime import DbTargets
from evaluation.harness.config import canonical_json
from evaluation.pilot.custody import PartitionBinding
from evaluation.pilot.w5_execution_evidence import ExecutionAudit
from evaluation.pilot.w5_execution_observer import _build_u_arm
from evaluation.pilot.w5_gate_analysis import ARMS, NOISE
from evaluation.pilot.w5_prospective_generator import generate_u_edition
from evaluation.pilot.w5_publisher import PublisherConfig, _reserve_observer_trace_dir, execute, slot_id
from evaluation.pilot.w5_sealed_scorer import _score
from evaluation.pilot.w5_user_publisher import PublicUsers
from tests.integration.schema import engine_database
from tests.integration.test_api_wiring_lifecycle_db import caller, world

EDITION = "internal-g5b-eight-v1"
REV = "977686195934e3f94f7e093e6c1f1004890c0a7e"
ZERO = "0" * 64


def now():
    return datetime.now(UTC).isoformat()


def write(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_bytes(canonical_json(value))
    temp.replace(path)


def digest(raw):
    return sha256(raw).hexdigest()


def generate(root):
    cohort = generate_u_edition(
        EDITION, seed=41390271, n_users=8, salt=bytes(32), observer_allowed_signers_sha256=ZERO
    )
    write(root / "manifest.json", cohort.manifest)
    (root / "public.json").write_bytes(cohort.public_bytes)
    (root / "sealed.json").write_bytes(cohort.sealed_bytes)


async def publish(root):
    public = PublicUsers.model_validate_json((root / "public.json").read_bytes())
    package = digest((root / "manifest.json").read_bytes())
    roster = tuple(f"u{i:03d}" for i in range(8))
    assert {(c.cluster, c.noise) for c in public.conditions} == {(u, n) for u in roster for n in NOISE}
    assert len(public.conditions) == 24
    cells = root / "cells"
    cells.mkdir()
    for case in public.conditions:
        for arm in ARMS:
            write(
                cells / f"{case.cluster}-{case.noise}-{arm}.json",
                dict(user=case.cluster, noise=case.noise, arm=arm, status="pending"),
            )
    os.environ["W5_OBSERVER_TRACE_DIR"] = str(root / "traces")
    deadline = datetime.now(UTC) + timedelta(hours=4)
    limit = asyncio.Semaphore(6)
    with _reserve_observer_trace_dir(package, "U") as trace:
        for user in roster:
            async with engine_database() as db, world(db) as (_, engine, schema):
                assert isinstance(engine.resolver, DbTargets)
                role = engine.resolver.runtime.role
                methods = {}
                for key in ("option", "form", "probe"):
                    h = digest(key.encode())
                    mid = await engine.call(
                        caller("alice", admin=True),
                        "register_method",
                        dict(name=key, version="1", params_schema_hash=h, idempotency_key=key),
                    )
                    methods[key] = dict(id=str(mid), version="1", params_hash=h)
                conn = dict(conninfo=db[0].database_url.get_secret_value(), autocommit=True, options=f"-c role={role}")
                db_stub = dict(host="db.invalid", port=5432, database="engine", login="engine_login")
                config = PublisherConfig.model_validate(
                    dict(
                        version=1,
                        edition=EDITION,
                        adapter="u-public-v3",
                        custody_authority="https://custody.invalid/",
                        custody=dict(db_stub, database="custody", login="publisher"),
                        engine=db_stub,
                        engine_schema=schema,
                        engine_role=role,
                        provider="frozen",
                        endpoints=("https://provider.invalid/",),
                        ca_sha256=ZERO,
                        queue_directory=str(root),
                        roster=roster,
                        methods=methods,
                        max_public_calls_per_arm=1200,
                        max_seconds_per_arm=600,
                        max_provider_calls=0,
                    )
                )
                write(root / f"{user}.config.json", config.model_dump(mode="json"))

                async def run(case, arm, config=config, conn=conn):
                    async with limit:
                        principal = "w5-" + digest(canonical_json([package, case.cluster, case.noise, arm]))
                        path = cells / f"{case.cluster}-{case.noise}-{arm}.json"
                        cell: dict[str, Any] = dict(
                            user=case.cluster,
                            noise=case.noise,
                            arm=arm,
                            principal=principal,
                            started=now(),
                            status="started",
                        )
                        write(path, cell)
                        try:
                            rows = await execute(
                                config, conn, package, case, arm, root, closes_at=deadline, trace=trace
                            )
                            cell.update(
                                status="predicted", rows=len(rows), prediction_sha256=digest(canonical_json(rows))
                            )
                        except Exception as exc:
                            cell.update(status="failed", error=type(exc).__name__)
                        options = root / f"{principal}.options.jsonl"
                        if options.exists():
                            cell["options"] = [json.loads(line) for line in options.read_text().splitlines()]
                        cell["ended"] = now()
                        write(path, cell)

                await asyncio.gather(*(run(c, a) for c in public.conditions if c.cluster == user for a in ARMS))
                print(user, "finished", now(), flush=True)


def commit(root):
    package = digest((root / "manifest.json").read_bytes())
    grid = []
    for path in sorted((root / "cells").glob("*.json")):
        cell = json.loads(path.read_bytes())
        if cell["status"] != "predicted":
            continue
        tr = root / "traces" / f"{package}-U" / (cell["principal"] + ".json")
        rows = json.loads(tr.read_bytes())["rows"]
        assert digest(canonical_json(rows)) == cell["prediction_sha256"]
        grid.extend(
            dict(id=slot_id(EDITION, cell["user"], cell["noise"], cell["arm"], step), decision=row)
            for step, row in enumerate(rows, 20)
        )
    raw = canonical_json(grid)
    with (root / ".publication.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        marker = root / "commitment.json"
        if marker.exists():
            raise FileExistsError("predictions_already_committed")
        payload = root / "predictions.json.gz"
        if payload.exists():
            if gzip.decompress(payload.read_bytes()) != raw:
                raise ValueError("uncommitted_payload_conflict")
        else:
            temporary = payload.with_suffix(".tmp")
            temporary.write_bytes(gzip.compress(raw, mtime=0))
            temporary.replace(payload)
        write(marker, dict(sha256=digest(raw), rows=len(grid), time=now()))


def score(root):
    manifest = json.loads((root / "manifest.json").read_bytes())
    package = digest(canonical_json(manifest))
    binding = PartitionBinding("U", EDITION, package, manifest["public_sha256"], manifest["sealed_sha256"])
    commitment = json.loads((root / "commitment.json").read_bytes())["sha256"]
    raw = gzip.decompress((root / "predictions.json.gz").read_bytes())
    arms = []
    for file in sorted((root / "traces" / f"{package}-U").glob("*.json")):
        trace = json.loads(file.read_bytes())
        correction = root / (trace["principal"] + ".correction.json")
        records = [correction.read_bytes()] if correction.exists() else []
        arms.append(_build_u_arm(trace, records))
    audit = ExecutionAudit(
        version=1,
        suite="U",
        edition=EDITION,
        package_sha256=package,
        public_sha256=binding.public_sha256,
        sealed_sha256=binding.sealed_sha256,
        prediction_sha256=commitment,
        observer_allowed_signers_sha256=ZERO,
        arms=tuple(arms),
    )
    audit_bytes = canonical_json(audit.model_dump(mode="json"))
    (root / "audit.json.gz").write_bytes(gzip.compress(audit_bytes, mtime=0))
    report = _score(raw, (root / "sealed.json").read_bytes(), binding, commitment, audit, digest(audit_bytes))
    (root / "scores.json.gz").write_bytes(gzip.compress(canonical_json(report), mtime=0))
    print(report["decision"], flush=True)


if __name__ == "__main__":
    command, location = sys.argv[1:]
    root = Path(location).resolve()
    if command == "publish":
        asyncio.run(publish(root))
    else:
        {"generate": generate, "commit": commit, "score": score}[command](root)

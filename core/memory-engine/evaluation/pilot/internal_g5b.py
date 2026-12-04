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
from evaluation.pilot.semantic_adapters import Trace, score_user_trace
from evaluation.pilot.w5_execution_evidence import ExecutionAudit
from evaluation.pilot.w5_execution_observer import _build_u_arm
from evaluation.pilot.w5_gate_analysis import ARMS, NOISE
from evaluation.pilot.w5_prospective_generator import generate_u_edition
from evaluation.pilot.w5_publisher import PublisherConfig, _reserve_observer_trace_dir, execute, slot_id
from evaluation.pilot.w5_sealed_scorer import ULabels, _score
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
    public_raw = (root / "public.json").read_bytes()
    manifest_raw = (root / "manifest.json").read_bytes()
    if digest(public_raw) != json.loads(manifest_raw)["public_sha256"]:
        raise ValueError("public_partition_digest_mismatch")
    public = PublicUsers.model_validate_json(public_raw)
    package = digest(manifest_raw)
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
        user, noise, arm = (cell[key] for key in ("user", "noise", "arm"))
        principal = "w5-" + digest(canonical_json([package, user, noise, arm]))
        if path.name != f"{user}-{noise}-{arm}.json" or cell["principal"] != principal:
            raise ValueError("cell_trace_mismatch")
        trace = json.loads((root / "traces" / f"{package}-U" / f"{principal}.json").read_bytes())
        identity = dict(edition=EDITION, package_sha256=package, suite="U", cluster=user, noise=noise, arm=arm)
        if trace.get("principal") != principal or any(trace.get(key) != value for key, value in identity.items()):
            raise ValueError("cell_trace_mismatch")
        rows = trace["rows"]
        if digest(canonical_json(rows)) != cell["prediction_sha256"]:
            raise ValueError("cell_digest_mismatch")
        grid.extend(
            dict(id=slot_id(EDITION, user, noise, arm, step), decision=row) for step, row in enumerate(rows, 20)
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


def partial(root):
    """After a stopped publisher, keep every planned status and score committed cells descriptively."""
    conditions = ["F4", "UM4", "diversity", "UM10/P-5/P-0", "UM10/P-10/P-5"]
    conditions.extend(f"UM8/{noise}/{arm}" for noise in NOISE for arm in ("P-10", "X-nosticky"))
    result: dict[str, Any] = dict(
        status="inconclusive",
        valid_cells=0,
        cells=[],
        external_confirmation=None,
        conditions=dict.fromkeys(conditions),
    )
    for i in range(8):
        for noise in NOISE:
            for arm in ARMS:
                user = f"u{i:03d}"
                path = root / "cells" / f"{user}-{noise}-{arm}.json"
                cell = (
                    json.loads(path.read_bytes())
                    if path.exists()
                    else dict(user=user, noise=noise, arm=arm, status="unattempted")
                )
                result["cells"].append(cell)
    try:
        if any(c["status"] == "predicted" for c in result["cells"]):
            if not (root / "commitment.json").exists():
                commit(root)
            raw = gzip.decompress((root / "predictions.json.gz").read_bytes())
            if digest(raw) != json.loads((root / "commitment.json").read_bytes())["sha256"]:
                raise ValueError("prediction_digest_mismatch")
            sealed = (root / "sealed.json").read_bytes()
            if digest(sealed) != json.loads((root / "manifest.json").read_bytes())["sealed_sha256"]:
                raise ValueError("sealed_digest_mismatch")
            labels = ULabels.model_validate_json(sealed)
            gold = {(g.user_id, g.noise): g for g in labels.conditions}
            grid = {r["id"]: r["decision"] for r in json.loads(raw)}
            for cell in result["cells"]:
                if cell["status"] != "predicted":
                    continue
                user, noise, arm = (cell[k] for k in ("user", "noise", "arm"))
                try:
                    rows = [grid[slot_id(EDITION, user, noise, arm, s)] for s in range(20, 88)]
                    if digest(canonical_json(rows)) != cell["prediction_sha256"]:
                        raise ValueError("cell_digest_mismatch")
                    fields = {
                        kind: [dict(time=20 + i, **rows[i]) for i in range(offset, 60, 3)]
                        for offset, kind in enumerate(("choices", "recommendations", "support"))
                    }
                    trace = Trace.model_validate_json(
                        canonical_json(
                            dict(
                                user_id=user,
                                noise=noise,
                                arm=arm,
                                **fields,
                                **rows[60],
                                reflection_rederived=rows[61:],
                            )
                        )
                    )
                    counts, metrics = score_user_trace(trace, gold[user, noise])
                    cell.update(counts=counts.model_dump(), metrics=metrics)
                    result["valid_cells"] += 1
                except (ValueError, TypeError, KeyError) as exc:
                    cell["descriptive_error"] = type(exc).__name__
    except (OSError, ValueError, TypeError, KeyError) as exc:
        result["scoring_error"] = type(exc).__name__
    write(root / "inconclusive.json", result)


if __name__ == "__main__":
    command, location = sys.argv[1:]
    root = Path(location).resolve()
    if command == "publish":
        asyncio.run(publish(root))
    else:
        {"generate": generate, "commit": commit, "score": score, "partial": partial}[command](root)

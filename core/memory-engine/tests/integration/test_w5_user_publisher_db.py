"""Drive the publisher's bound engine adapter against an invented timeline."""

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from custom_memory_engine.api.runtime import DbTargets
from evaluation.pilot.w5_gate_analysis import ARMS
from evaluation.pilot.w5_public_personalization import archive
from evaluation.pilot.w5_publisher import PublisherConfig, execute
from evaluation.pilot.w5_user_publisher import Condition, Event, History
from tests.integration.test_api_wiring_lifecycle_db import caller, database, world  # noqa: F401
from tests.integration.test_w5_public_personalization_db import events

pytestmark = pytest.mark.integration


async def test_publisher_runs_all_arms_from_a_public_timeline(database, tmp_path: Path) -> None:  # noqa: F811
    full = {t.key: Event(**asdict(t)) for t in archive()}
    histories = []
    for slot in range(2):
        group = tuple(full[f"archive-{slot}-{i}"] for i in range(128))
        histories.append(History(discovery=group[:40], held_out=group[40:120], controls=group[120:]))
    case = Condition(
        cluster="invented",
        noise="consistent",
        history=(histories[0], histories[1]),
        turns=tuple(Event(**asdict(t)) for t in events("red", "consistent")),
    )
    async with world(database) as (_, engine, schema):
        assert isinstance(engine.resolver, DbTargets)
        methods = {}
        for key in ("option", "form", "probe"):
            digest = sha256(key.encode()).hexdigest()
            mid = await engine.call(
                caller("alice", admin=True),
                "register_method",
                {"name": key, "version": "1", "params_schema_hash": digest, "idempotency_key": key},
            )
            methods[key] = dict(id=str(mid), version="1", params_hash=digest)
        db = dict(host="db.invalid", port=5432, database="engine", login="engine_login")
        config = PublisherConfig.model_validate(
            dict(
                version=1,
                adapter="u-public-v1",
                edition="invented",
                custody_authority="https://custody.invalid/",
                custody=dict(db, database="custody", login="publisher"),
                engine=db,
                engine_schema=schema,
                engine_role=engine.resolver.runtime.role,
                provider="frozen",
                endpoints=("https://provider.invalid/",),
                ca_sha256="0" * 64,
                queue_directory=str(tmp_path),
                roster=("invented",),
                methods=methods,
                max_public_calls_per_arm=1200,
                max_seconds_per_arm=120,
                max_provider_calls=0,
            )
        )
        # Start every connection under the restricted role, including host witness inserts.
        connection = dict(
            conninfo=database[0].database_url.get_secret_value(),
            autocommit=True,
            options=f"-c role={engine.resolver.runtime.role}",
        )
        closes = datetime.now(UTC) + timedelta(hours=1)
        results: dict[str, list[Any]] = {
            arm: await execute(config, connection, "a" * 64, case, arm, tmp_path, closes_at=closes) for arm in ARMS
        }
    assert all(len(rows) == 68 for rows in results.values())
    assert [sum(r["personalized"] for r in results[arm][:60:3]) for arm in ("P-0", "P-5", "P-10")] == [0, 5, 10]
    assert results["P-10"][-7:] == [False] * 7
    assert results["X-nosticky"][-7:] == [True] * 7
    assert {r["action"] for r in results["P-10"][1:60:3]} == {"blue", "amber"}
    assert all(r["precedents"] for r in results["P-10"][2:60:3])
    assert results["P-10"][60]["snapshots"][-1]["preferences"]["pref_2"] == "red"

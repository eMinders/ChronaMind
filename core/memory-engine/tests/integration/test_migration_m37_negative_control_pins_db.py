"""Verify migrations and public reporting of separate negative-control artifact pins."""

from typing import LiteralString, cast

import pytest
from psycopg.errors import CheckViolation

from custom_memory_engine.api.entry import EntryError
from custom_memory_engine.engine.statistics import ArtifactStats
from tests.integration.rollbacks import rollback_sql
from tests.integration.test_api_wiring_lifecycle_db import caller, grounded, inferred, record, world
from tests.integration.test_api_wiring_structure import database  # noqa: F401

pytestmark = pytest.mark.integration


async def test_control_pins_are_distinct_readable_and_preserved_on_rollback(database) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _):
        await inferred(conn, "inference")
        await grounded(conn, "control")
        await grounded(conn, "foreign", user="bob")
        ctx = caller("alice", "B")
        for invalid in ("src-inference", "held-inference", "foreign"):
            with pytest.raises(EntryError):
                await engine.call(
                    ctx,
                    "verify",
                    {
                        "artifact_id": "inference",
                        "verification": record("inference", negative_control_artifact_ids=[invalid]),
                    },
                )
        await engine.call(
            ctx,
            "verify",
            {
                "artifact_id": "inference",
                "verification": record("inference", negative_control_artifact_ids=["control"]),
            },
        )
        stats = await engine.call(ctx, "stats", {"artifact_id": "inference"})
        assert isinstance(stats, ArtifactStats)
        assert stats.verified_negative_control_ids == ("control",)
        assert stats.verified_held_out_ids == ("held-inference",)
        with pytest.raises(CheckViolation):
            async with conn.transaction():
                await conn.execute(cast(LiteralString, rollback_sql(from_version=37, to_version=36)), prepare=False)
        assert await engine.call(ctx, "stats", {"artifact_id": "inference"}) == stats

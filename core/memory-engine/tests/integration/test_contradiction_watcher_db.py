"""Synthetic link receipts through the deployment's public API under PostgreSQL RLS."""

from typing import cast

import pytest

from chronamind_cognition.contradiction_watcher import WatchJournal, watch_contradictions
from custom_memory_engine.api.entry import EntryError
from tests.integration.test_api_wiring_lifecycle_db import grounded, inferred, world
from tests.integration.test_api_wiring_structure import caller, database  # noqa: F401
from tests.integration.test_migration_m1 import rows

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("scenario", "action"),
    [("inference", "refute"), ("claim", "confirm"), ("tier_b", "refuse"), ("protected", "refuse")],
)
async def test_watcher_receipts(database, scenario, action, monkeypatch):  # noqa: F811
    ctx = caller("alice", "B")
    dsn = database[0].database_url.get_secret_value()
    journal = WatchJournal(dsn, queue_name=f"watch-{scenario}")
    async with world(database) as (conn, engine, _):
        if scenario == "claim":
            await grounded(conn, "target")
        else:
            await inferred(conn, "target")
        await grounded(
            conn, "evidence", content="medical diagnosis" if scenario == "protected" else "A later observation"
        )
        edge = cast(
            str,
            await engine.call(
                ctx if scenario == "tier_b" else caller("alice"),
                "link",
                {"from": "evidence", "to": "target", "type": "contradicts"},
            ),
        )
        assert await watch_contradictions(engine, caller("bob", "B"), [edge], journal=journal) == ()
        if action == "refute":
            original = engine.call

            async def changed(caller_ctx, operation, arguments):
                if operation == "refute":
                    raise EntryError("precondition_failed", "contradiction_changed")
                return await original(caller_ctx, operation, arguments)

            with monkeypatch.context() as patch:
                patch.setattr(engine, "call", changed)
                assert await watch_contradictions(engine, ctx, [edge], journal=journal) == ()
            assert await rows(conn, "SELECT lifecycle FROM memory_version WHERE id='target'") == [("inferred",)]
        result = await watch_contradictions(engine, ctx, [edge], journal=journal)
        assert [(x.action, x.artifact_id, x.evidence_id) for x in result] == [(action, "target", "evidence")]
        assert (
            await watch_contradictions(engine, ctx, [edge], journal=WatchJournal(dsn, queue_name=f"watch-{scenario}"))
            == ()
        )
        effects = await rows(conn, "SELECT lifecycle FROM memory_version WHERE id='target'")
        assert effects == [("retired" if action == "refute" else "asserted" if scenario == "claim" else "inferred",)]
        assert await rows(conn, "SELECT count(*) FROM audit_event WHERE event_type='lifecycle_refuted'") == [
            (int(action == "refute"),)
        ]

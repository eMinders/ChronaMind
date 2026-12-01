"""Public refutation, recovery by revision, and evidence erasure against disposable PostgreSQL."""

import pytest

from custom_memory_engine.api.entry import EntryError
from custom_memory_engine.api.runtime import Receipt
from tests.integration.test_api_wiring_lifecycle_db import grounded, inferred, world
from tests.integration.test_api_wiring_structure import caller, database, rows  # noqa: F401
from tests.integration.test_read_path_db import episode

pytestmark = pytest.mark.integration


async def test_recovery_preserves_the_revision_and_replays_the_original_receipt(database) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _):
        b = caller("alice", "B")
        await inferred(conn, "prior")
        await conn.execute("SELECT set_config('app.clock', '2026-04-01T00:00:00Z', false)")
        await inferred(conn, "narrowed", content="alice prefers mornings only on Fridays")
        await engine.call(b, "link", {"from": "narrowed", "to": "prior", "type": "refines"})
        counter = await engine.call(
            b, "ingest_episode", episode("/u/alice/", "counter", "Afternoons work on Tuesdays")
        )
        assert isinstance(counter, Receipt)
        args = {
            "artifact_id": "prior",
            "reason": "counter_observed",
            "counter_evidence": [{"type": "tool", "ref": counter.id}],
        }
        first = await engine.call(b, "refute", args)
        assert isinstance(first, Receipt) and first.effect == "retired"
        assert await engine.call(b, "refute", args) == first
        audit = await rows(
            conn,
            "SELECT details,event_at FROM audit_event WHERE event_type='lifecycle_refuted' AND memory_ref='prior'",
        )
        assert len(audit) == 1
        details, event_at = audit[0]
        assert isinstance(details, dict)
        assert event_at == first.recorded_at
        assert (details["refutation_decision"], details["successor_id"], details["reason_code"]) == (
            "recovered",
            "narrowed",
            "counter_observed",
        )
        assert details["method_id"] and details["counter_evidence_linked"] == 1
        assert "Afternoons" not in str(details)
        assert await rows(conn, "SELECT lifecycle FROM memory_version WHERE id='narrowed'") == [("inferred",)]
        assert await rows(conn, "SELECT refutation_attempts FROM abstraction_stats WHERE version_id='prior'") == [(4,)]
        with pytest.raises(EntryError) as changed:
            await engine.call(b, "refute", {**args, "reason": "different_attempt"})
        assert changed.value.detail == "already_retired"
        [(key,)] = await rows(conn, "SELECT memory_key FROM memory_version WHERE id=%s", (counter.id,))
        await engine.call(caller("alice"), "delete", {"scope": "memory", "target_ref": key, "deletion_epoch": 1})
        assert await rows(conn, "SELECT id FROM association WHERE from_id=%s", (counter.id,)) == []
        assert await rows(conn, "SELECT lifecycle FROM memory_version WHERE id='prior'") == [("retired",)]


async def test_each_counter_must_be_readable_grounded_in_scope_and_current(database) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _):
        b = caller("alice", "B")
        await inferred(conn, "belief")
        await grounded(conn, "good")
        await grounded(conn, "foreign", user="bob")
        other = await engine.call(b, "ingest_episode", episode("/u/alice/elsewhere/", "other", "elsewhere"))
        future = await engine.call(
            b,
            "ingest_episode",
            {**episode("/u/alice/", "future", "future event"), "event_time": "2100-01-01T00:00:00Z"},
        )
        assert isinstance(other, Receipt) and isinstance(future, Receipt)
        good = {"type": "turn", "ref": "good"}
        args = {"artifact_id": "belief", "reason": "counter_observed", "counter_evidence": [good]}
        for evidence, expected in [
            ({"type": "turn", "ref": "missing"}, "forbidden"),
            ({"type": "turn", "ref": "foreign"}, "forbidden"),
            ({"type": "tool", "ref": other.id}, "forbidden"),
            ({"type": "tool", "ref": future.id}, "precondition_failed"),
            ({"type": "turn", "ref": "belief"}, "precondition_failed"),
            ({**good, "content_hash": "0" * 64}, "precondition_failed"),
            ({**good, "span": "fabricated"}, "precondition_failed"),
        ]:
            with pytest.raises(EntryError) as refused:
                await engine.call(b, "refute", {**args, "counter_evidence": [good, evidence]})
            assert refused.value.code == expected
        with pytest.raises(EntryError) as tier:
            await engine.call(caller("alice", "C"), "refute", args)
        assert tier.value.code == "forbidden"
        assert await rows(conn, "SELECT count(*) FROM association WHERE to_id='belief'") == [(0,)]
        assert await rows(conn, "SELECT count(*) FROM audit_event WHERE event_type='lifecycle_refuted'") == [(0,)]
        assert await rows(conn, "SELECT lifecycle FROM memory_version WHERE id='belief'") == [("inferred",)]
        private_reason = "private_fixture_word"
        first = await engine.call(b, "refute", {**args, "reason": private_reason})
        assert isinstance(first, Receipt) and first.effect == "retired"
        await engine.call(caller("alice"), "delete", {"scope": "memory", "target_ref": "good"})
        audit = await rows(conn, "SELECT details FROM audit_event WHERE event_type='lifecycle_refuted'")
        assert len(audit) == 1 and private_reason not in str(audit)
        assert isinstance(audit[0][0], dict) and audit[0][0]["reason_code"] == "other_refutation"
        assert await rows(
            conn, "SELECT details->>'refutation_decision' FROM audit_event WHERE event_type='lifecycle_refuted'"
        ) == [("retired",)]

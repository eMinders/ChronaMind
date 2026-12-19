"""PostgreSQL regressions for slot-alias supersession, export filtering, reseal guards, and slow-lane queueing."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from custom_memory_engine.api.ingest_handlers import register_ingest_handlers
from custom_memory_engine.api.runtime import Receipt
from custom_memory_engine.engine.export import export_snapshot, manifest_digest
from custom_memory_engine.engine.index_maintenance import reseal_closure_hashes
from custom_memory_engine.engine.ingest import TurnInput, persist_turn
from custom_memory_engine.grounding.sources import canonical_hash
from custom_memory_engine.scope.access import Selector, resolve_read_set
from custom_memory_engine.semantic.contracts import AdjudicatedRelation, ExtractedClaim
from custom_memory_engine.semantic.ingestor import ingest_turn
from tests.integration.test_api_wiring_structure import caller, database  # noqa: F401
from tests.integration.test_api_wiring_structure import world as structure_world
from tests.integration.test_migration_m1 import rows
from tests.integration.test_semantic_ingestor_db import (
    FakeAdjudicator,
    FakeEmbedder,
    FakeExtractor,
    turn,
    write_episode,
)

pytestmark = pytest.mark.integration
NOW = datetime(2026, 3, 10, 12, tzinfo=UTC)


async def test_non_preference_slot_alias_supersedes_prior_belief(database) -> None:  # noqa: F811
    """Adjudicating an update across two open non-preference slots (residence -> home_city) closes the old belief."""
    async with structure_world(database) as (conn, engine, schema):
        runtime = engine.resolver.runtime  # type: ignore[attr-defined]
        first_claim = ExtractedClaim(
            content="User lives in Berlin",
            verbatim_quote="live in Berlin",
            cardinality="single",
            semantic_slot="residence",
        )
        second_claim = ExtractedClaim(
            content="User lives in Tokyo",
            verbatim_quote="moved to Tokyo",
            cardinality="single",
            semantic_slot="home_city",
        )
        async with runtime.session("alice") as session:
            first = await ingest_turn(
                session,
                user_id="alice",
                scope_path="/u/alice/",
                turn=turn("I live in Berlin", turn_id="t1"),
                write_episode=write_episode,
                extractor=FakeExtractor(first_claim),
                embedder=FakeEmbedder(),
                schema_name=schema,
            )
        existing_id = first.claims[0].version_id
        assert existing_id is not None
        async with runtime.session("alice") as session:
            second = await ingest_turn(
                session,
                user_id="alice",
                scope_path="/u/alice/",
                turn=turn("I moved to Tokyo", turn_id="t2"),
                write_episode=write_episode,
                extractor=FakeExtractor(second_claim),
                embedder=FakeEmbedder(),
                adjudicator=FakeAdjudicator(AdjudicatedRelation(existing_id=existing_id, relation="update")),
                schema_name=schema,
            )
        assert second.claims[0].outcome == "superseded"
        current = await rows(
            conn,
            "SELECT content, semantic_slot FROM memory_version WHERE status = 'active' AND upper_inf(recorded_range)",
        )
        assert current == [("User lives in Tokyo", "home_city")]


async def test_export_snapshot_excludes_retired_and_closed_rows(database) -> None:  # noqa: F811
    """Export manifests only include active, current, non-retired artifacts."""
    async with structure_world(database) as (conn, engine, schema):
        runtime = engine.resolver.runtime  # type: ignore[attr-defined]
        register_ingest_handlers(engine, runtime)
        async with runtime.session("alice") as session:
            await persist_turn(
                session,
                TurnInput("t-exp", "alice", "s-alice", 901, "user", "active claim and retired claim", NOW),
                schema_name=schema,
            )
        active = await engine.call(
            caller("alice", "B"),
            "assert",
            {
                "content": "active claim",
                "kind": "claim",
                "scope": "/u/alice/",
                "event_range": None,
                "evidence": [
                    {
                        "type": "turn",
                        "ref": "t-exp",
                        "span": "active claim",
                        "content_hash": canonical_hash("active claim and retired claim"),
                    }
                ],
                "idempotency_key": "exp-active",
            },
        )
        retracted = await engine.call(
            caller("alice", "B"),
            "assert",
            {
                "content": "retired claim",
                "kind": "claim",
                "scope": "/u/alice/",
                "event_range": None,
                "evidence": [
                    {
                        "type": "turn",
                        "ref": "t-exp",
                        "span": "retired claim",
                        "content_hash": canonical_hash("active claim and retired claim"),
                    }
                ],
                "idempotency_key": "exp-retired",
            },
        )
        assert isinstance(active, Receipt) and isinstance(retracted, Receipt)
        await engine.call(
            caller("alice", "B"),
            "retract_own",
            {"artifact_id": retracted.id, "reason": "user_withdrew"},
        )
        read_set = resolve_read_set("alice", [Selector.of("/u/alice/")], ())
        async with runtime.session("alice") as session:
            manifest = await export_snapshot(
                session, user_id="alice", read_set=read_set, selected=("/u/alice/",), schema_name=schema
            )
        assert manifest.artifact_count == 1
        assert manifest.manifest_digest == manifest_digest([active.id])


async def test_reseal_closure_hashes_does_not_overwrite_verified_abstraction_hash(database) -> None:  # noqa: F811
    """Scheduled closure_hash maintenance must never silently clear staleness on a verified abstraction."""
    async with structure_world(database) as (conn, engine, schema):
        runtime = engine.resolver.runtime  # type: ignore[attr-defined]
        register_ingest_handlers(engine, runtime)
        async with runtime.session("alice") as session:
            await persist_turn(
                session,
                TurnInput("t-res", "alice", "s-alice", 902, "user", "support text", NOW),
                schema_name=schema,
            )
        src = await engine.call(
            caller("alice", "B"),
            "assert",
            {
                "content": "support text",
                "kind": "claim",
                "scope": "/u/alice/",
                "event_range": None,
                "evidence": [
                    {
                        "type": "turn",
                        "ref": "t-res",
                        "span": "support text",
                        "content_hash": canonical_hash("support text"),
                    }
                ],
                "idempotency_key": "res-src",
            },
        )
        assert isinstance(src, Receipt)
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.user_id', 'alice', true)")
            await conn.execute(
                "INSERT INTO memory_version (id, memory_key, user_id, status, lifecycle, kind, subject_key, "
                "predicate_key, single_valued, content, event_range, recorded_range, layer, scope_path, visibility, "
                "created_by, created_tier, method_id) "
                "VALUES ('v-abs', 'mk-abs', 'alice', 'active', 'inferred', 'abstraction', 'self', 'statement', false, "
                "'verified abs', tstzrange(%s, NULL), tstzrange(transaction_timestamp() + interval '1 second', NULL), "
                "'persona', '/u/alice/', 'private', "
                "'alice', 'B', 'm-v1-persona')",
                (NOW,),
            )
            await conn.execute(
                "INSERT INTO memory_derivation VALUES ('v-abs', %s, 'alice', 'consolidation')",
                (src.id,),
            )
            await conn.execute(
                "INSERT INTO verification (id, version_id, user_id, held_out_split_id, verified_on, "
                "negative_control_slice_id, support_window, held_out_window, support_context_key, "
                "held_out_context_key, outcome) "
                "VALUES ('ver-abs', 'v-abs', 'alice', 'split-1', now(), 'neg-1', "
                "'[2026-01-01T00:00:00Z,2026-02-01T00:00:00Z)'::tstzrange, "
                "'[2026-02-01T00:00:00Z,2026-03-01T00:00:00Z)'::tstzrange, 'ctx-a', 'ctx-b', 'verified')"
            )
            await conn.execute(
                "INSERT INTO verification_artifact (verification_id, user_id, role, artifact_id) "
                "VALUES ('ver-abs', 'alice', 'support', 'sup-1'), ('ver-abs', 'alice', 'held_out', 'held-1')"
            )
            await conn.execute(
                "UPDATE abstraction_stats SET support_count = 40, counter_count = 0, undetermined_count = 0, "
                "opportunity_count = 40, verification_status = 'verified', closed_over_hash = %s, "
                "confidence_method_id = 'm-v1-persona', refutation_attempts = 3 WHERE version_id = 'v-abs'",
                ("0" * 64,),
            )
        async with runtime.session("alice") as session:
            changed = await reseal_closure_hashes(session, "alice", schema_name=schema)
        assert changed == 0
        stored = await rows(conn, "SELECT closed_over_hash FROM abstraction_stats WHERE version_id = 'v-abs'")
        assert stored == [("0" * 64,)]


async def test_ingest_episode_enqueues_slow_lane_extraction_when_enabled(database) -> None:  # noqa: F811
    """When enqueue_extraction=True, turn-backed ingest_episode enqueues a semantic_extraction job."""
    async with structure_world(database) as (conn, engine, schema):
        runtime = engine.resolver.runtime  # type: ignore[attr-defined]
        register_ingest_handlers(engine, runtime, enqueue_extraction=True)
        utterance = TurnInput(
            turn_id="t-enq",
            user_id="alice",
            session_id="s-alice",
            sequence_no=903,
            role="user",
            content="I switched to Neovim.",
            occurred_at=NOW,
        )
        async with runtime.session("alice") as session:
            await persist_turn(session, utterance, schema_name=schema)
        receipt = await engine.call(
            caller("alice"),
            "ingest_episode",
            {
                "scope": "/u/alice/",
                "content": utterance.content,
                "source": {
                    "type": "turn",
                    "ref": utterance.turn_id,
                    "span": utterance.content,
                    "content_hash": canonical_hash(utterance.content),
                },
                "event_time": NOW.isoformat(),
                "idempotency_key": "ep-enq-1",
            },
        )
        assert isinstance(receipt, Receipt)
        jobs = await rows(conn, "SELECT kind, turn_id, status FROM job WHERE user_id = 'alice'")
        assert jobs == [("semantic_extraction", "t-enq", "queued")]


async def test_recent_turn_context_omits_erased_turns_while_keeping_unmarked_turns(database) -> None:  # noqa: F811
    """Security regression: earlier turns marked in erased_turn must never be loaded as LLM extraction context."""
    from datetime import timedelta

    from custom_memory_engine.worker.loop import _recent_turn_context

    async with structure_world(database) as (conn, engine, schema):
        runtime = engine.resolver.runtime  # type: ignore[attr-defined]
        t_keep = TurnInput(
            turn_id="t-ctx-keep",
            user_id="alice",
            session_id="s-alice",
            sequence_no=910,
            role="user",
            content="I work on ChronaMind.",
            occurred_at=NOW,
        )
        t_erased = TurnInput(
            turn_id="t-ctx-erased",
            user_id="alice",
            session_id="s-alice",
            sequence_no=911,
            role="user",
            content="SECRET_ERASED_CANARY_TOKEN",
            occurred_at=NOW + timedelta(seconds=10),
        )
        t_target = TurnInput(
            turn_id="t-ctx-target",
            user_id="alice",
            session_id="s-alice",
            sequence_no=912,
            role="user",
            content="I prefer dark mode there.",
            occurred_at=NOW + timedelta(seconds=20),
        )
        async with runtime.session("alice") as session:
            for context_turn in (t_keep, t_erased, t_target):
                await persist_turn(session, context_turn, schema_name=schema)

        # Mark the middle turn as erased (simulating a deletion that retained the turn row with an erased_turn marker).
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.user_id', 'alice', true)")
            await conn.execute("INSERT INTO erased_turn (turn_id, user_id) VALUES ('t-ctx-erased', 'alice')")

        async with runtime.session("alice") as session:
            context = await _recent_turn_context(session, t_target, schema)

        joined = "\n".join(context)
        assert "I work on ChronaMind." in joined
        assert "SECRET_ERASED_CANARY_TOKEN" not in joined

"""Preference recall and alias resolution through the real governed write."""

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from custom_memory_engine.semantic import conflict
from custom_memory_engine.semantic.contextual import load_current_preference_offers
from custom_memory_engine.semantic.contracts import AdjudicatedRelation, ExtractedClaim, TemporalBounds
from custom_memory_engine.semantic.ingestor import ingest_turn
from tests.integration.test_api_wiring_structure import database, world  # noqa: F401
from tests.integration.test_migration_m1 import rows
from tests.integration.test_semantic_ingestor_db import (
    NOW,
    FakeAdjudicator,
    FakeEmbedder,
    FakeExtractor,
    ingest,
    turn,
    write_episode,
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("enabled", "opinion", "dense"),
    [
        (False, "update", False),
        (True, "update", False),
        (True, "update", True),
        (True, "unrelated", False),
        (True, None, False),
    ],
)
async def test_only_an_offered_and_confirmed_alias_closes_the_prior(database, enabled, opinion, dense):  # noqa: F811
    old, new = "Send project alerts by email.", "I now want notifications in Slack."
    async with world(database) as (conn, engine, schema):
        first = await ingest(
            engine,
            schema,
            turn(old),
            extractor=FakeExtractor(
                ExtractedClaim(old, old, semantic_slot="project_notice_channel", um_facet="preference")
            ),
        )
        old_id = first.claims[0].version_id
        assert old_id is not None
        judge = FakeAdjudicator(*([AdjudicatedRelation(old_id, opinion)] if opinion else []))
        when = NOW + timedelta(days=1)
        report = await ingest(
            engine,
            schema,
            replace(turn(new, turn_id="t2"), occurred_at=when),
            extractor=FakeExtractor(
                ExtractedClaim(new, new, semantic_slot="notification_channel", um_facet="preference")
            ),
            adjudicator=judge,
            include_current_self_preferences=enabled,
            embedder=FakeEmbedder() if dense else None,
        )
        assert judge.seen == (((old_id, old),) if enabled else ())
        updated = enabled and opinion == "update"
        assert report.claims[0].outcome == ("superseded" if updated else "written")
        observed = await rows(
            conn,
            "SELECT v.semantic_slot, v.content, e.turn_id, e.evidence_span, "
            "upper_inf(v.recorded_range), v.event_range @> %s "
            "FROM memory_version v JOIN memory_evidence e ON e.version_id=v.id "
            "ORDER BY e.turn_id, lower(v.recorded_range)",
            (when,),
        )
        expected = [("project_notice_channel", old, "t1", old, not updated, True)]
        if updated:
            expected.append(("project_notice_channel", old, "t1", old, True, False))
        expected.append(("notification_channel", new, "t2", new, True, True))
        assert observed == expected


async def store(engine, schema, index, text, slot, *, user="alice", scope=None, bounds=None, **options):
    utterance = replace(
        turn(text, turn_id=f"t{index}"), user_id=user, session_id=f"s-{user}", occurred_at=NOW + timedelta(days=index)
    )
    preference = ExtractedClaim(
        text, text, um_facet="preference", semantic_slot=slot, temporal=bounds or TemporalBounds()
    )
    async with engine.resolver.runtime.session(user) as session:
        report = await ingest_turn(
            session,
            user_id=user,
            scope_path=scope or f"/u/{user}/",
            turn=utterance,
            extractor=FakeExtractor(preference),
            write_episode=write_episode,
            schema_name=schema,
            **options,
        )
    return report.claims[0]


@pytest.mark.parametrize("case", ["duplicate", "occupied", "backdated", "stale_duplicate", "stale_update"])
async def test_alias_writes_check_the_exact_target_and_destination(database, case, monkeypatch):  # noqa: F811
    async with world(database) as (conn, engine, schema):
        old = await store(engine, schema, 1, "I use email for notices.", "notice_channel")
        existing = old.version_id
        assert isinstance(existing, str)
        if case == "occupied":
            await store(engine, schema, 2, "Chat is the usual place.", "notification_channel")
        if case.startswith("stale"):
            await store(engine, schema, 2, "Send mail by post.", "notice_channel")

            async def stale(*args, **kwargs):
                return (conflict.Neighbour(existing, "I use email for notices.", 0.0, 0, "notice_channel"),)

            monkeypatch.setattr(conflict, "recall_neighbours", stale)
        relation = "duplicate" if case.endswith("duplicate") else "update"
        before = await rows(conn, "SELECT id, content, recorded_range, event_range FROM memory_version ORDER BY id")
        result = await store(
            engine,
            schema,
            3,
            "Please use Slack from now on.",
            "notification_channel",
            bounds=TemporalBounds(start=NOW.isoformat()) if case == "backdated" else None,
            adjudicator=FakeAdjudicator(AdjudicatedRelation(existing, relation)),
            include_current_self_preferences=True,
        )
        assert result.outcome == ("reinforced" if case == "duplicate" else "conflict")
        assert (
            await rows(
                conn,
                "SELECT id, content, recorded_range, event_range FROM memory_version "
                "WHERE status='active' ORDER BY id",
            )
            == before
        )
        assert await rows(conn, "SELECT reinforcement_count FROM memory_version WHERE id=%s", (existing,)) == [
            (int(case == "duplicate"),)
        ]


async def test_recall_caps_recent_expansion_and_binds_an_older_semantic_hit(database):  # noqa: F811
    async with world(database) as (conn, engine, schema):
        oldest = "Email alerts only for ordinary project notices."
        await store(engine, schema, 1, oldest, "notice_channel")
        for index in range(2, 14):
            await store(engine, schema, index, f"Tea choice {index}.", f"slot_{index}")
        await store(engine, schema, 15, "Bob wants coffee.", "other", user="bob")
        await store(engine, schema, 16, "A separate preference.", "other", scope="/u/alice/p/work/")
        await store(
            engine,
            schema,
            17,
            "A previous choice.",
            "elapsed",
            bounds=TemporalBounds(end=(NOW + timedelta(days=18)).isoformat()),
        )
        # Event time is deliberately before the future preference and after the elapsed preference.
        await store(engine, schema, 21, "Future preference.", "future")
        when = NOW + timedelta(days=20)
        (belief,) = (await rows(conn, "SELECT max(lower(recorded_range)) FROM memory_version"))[0]
        assert isinstance(belief, datetime)

        async def recall(limit):
            return await conflict.recall_neighbours(
                conn,
                user_id="alice",
                scope_path="/u/alice/",
                subject_key="self",
                content=oldest,
                preference_at=(when, belief),
                schema_name=schema,
                limit=limit,
            )

        offers = await load_current_preference_offers(
            conn, user_id="alice", scope_path="/u/alice/", event_at=when, belief_at=belief, schema_name=schema
        )
        assert [(o.slot, o.literal) for o in offers] == [(f"slot_{i}", f"Tea choice {i}.") for i in (13, 12, 11)]
        assert len({o.handle for o in offers}) == 3
        page = await recall(10)
        assert [(item.content, item.preference_slot) for item in page] == [
            (oldest, "notice_channel"),
            *[(f"Tea choice {i}.", f"slot_{i}") for i in (13, 12, 11)],
        ]
        assert await recall(2) == page[:2]
        assert await recall(10) == page
        assert (
            await conflict.recall_neighbours(
                conn,
                user_id="alice",
                scope_path="/u/alice/",
                subject_key="self",
                content=oldest,
                preference_at=(when, NOW - timedelta(days=1000)),
                schema_name=schema,
            )
            == ()
        )

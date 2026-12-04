"""Contextual preference extraction through the real queue, with an offline JSON client."""

import json
from datetime import timedelta

import httpx
import pytest

from custom_memory_engine.integrations.openai_compatible import ChatClient, OpenAiCompatibleExtractor
from custom_memory_engine.worker import run_once
from tests.integration.test_migration_m1 import database  # noqa: F401
from tests.integration.test_worker_loop_db import T0, Relations, world
from tests.test_preference_language import proposal

pytestmark = pytest.mark.integration
VERSION = "extract-v6-contextual-preference"
OLD = "Please use bullet points for my regular reviews."
NEW = "Write paragraphs for all my reviews from this one onward."
RIVAL = "Use a table for all my reviews."


@pytest.mark.parametrize(
    "scenario", ["update", "alias", "duplicate", "stale", "occupied", "missing", "bad_handle", "assistant"]
)
async def test_contextual_worker_mutates_only_the_exact_current_user_preference(database, scenario):  # noqa: F811
    async with world(database) as w:
        judge = Relations(w.spy)
        seen = []

        async def turn(identifier, text, sequence, *, role="user"):
            await w.turn(identifier, text, sequence)
            await w.owner.execute(
                "UPDATE turn SET occurred_at=%s, role=%s WHERE id=%s",
                (T0 + timedelta(hours=sequence), role, identifier),
            )
            await w.owner.commit()

        async def reply(request):
            w.spy.mark("extract")
            messages = json.loads(request.content)["messages"]
            user = messages[1]["content"]
            text, _, options = user.partition("TURN:\n")[2].partition(
                "\n\nCurrent self-preference options (context only):\n"
            )
            offers = [json.loads(line) for line in options.splitlines()]
            seen.append((text, offers))
            own_slot = "new_format" if scenario == "alias" and text == NEW else "feedback_format"
            selection = None
            if text == NEW and scenario == "stale":
                # Complete a competing worker job while the first model invocation is in flight.
                await turn("rival", RIVAL, 2)
                assert await run_once(w.worker, "alice", settings) == "done:job-rival"
            if text == OLD and len(seen) == 1 and scenario == "occupied":
                await turn("rival", RIVAL, 1)
                assert await run_once(w.worker, "alice", settings) == "done:job-rival"
            if offers and scenario != "missing":
                selection = {
                    "handle": "unoffered" if scenario == "bad_handle" else offers[0]["handle"],
                    "relation": "duplicate" if scenario == "duplicate" else "update",
                    "claim_index": 0,
                }
            claim = proposal(text, "current_default", semantic_slot=own_slot, target=selection)
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"claims": [claim]})}}]})

        client = ChatClient("http://offline", "fixture", "local", transport=httpx.MockTransport(reply))
        settings = w.settings(
            extractor=OpenAiCompatibleExtractor(client, prompt_version=VERSION),
            contextual_preference_extraction=True,
            include_current_self_preferences=True,
            adjudicator=judge,
        )
        try:
            await turn("seed", OLD, 0)
            assert await run_once(w.worker, "alice", settings) == "done:job-seed"
            if scenario != "occupied":
                await turn(
                    "change",
                    OLD if scenario == "duplicate" else NEW,
                    3,
                    role="assistant" if scenario == "assistant" else "user",
                )
                assert await run_once(w.worker, "alice", settings) == "done:job-change"
        finally:
            await client.aclose()
        assert not judge.seen
        assert w.spy.states == ["extract:idle"] * (3 if scenario == "stale" else 2)
        assert not seen[0][1]
        if scenario in ("assistant", "occupied"):
            assert not seen[1][1]
        else:
            (offered,) = seen[1][1]
            assert offered == {"handle": offered["handle"], "literal": OLD, "slot": "feedback_format"}
            assert len(offered["handle"]) == 16
        current = await w.rows(
            "SELECT v.content, e.evidence_span, v.reinforcement_count FROM memory_version v "
            "JOIN memory_evidence e ON e.version_id=v.id WHERE upper_inf(v.recorded_range) "
            "AND upper_inf(v.event_range) AND v.status='active' AND v.um_facet='preference'"
        )
        expected = NEW if scenario in ("update", "alias") else RIVAL if scenario in ("stale", "occupied") else OLD
        assert current == [(expected, expected, int(scenario == "duplicate"))]

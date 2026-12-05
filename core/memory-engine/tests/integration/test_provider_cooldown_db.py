"""A deferred change reaches current-state recall through its original queued turn."""

import asyncio
import json
from datetime import timedelta

import httpx
import pytest
from psycopg import sql
from structlog.testing import capture_logs

from custom_memory_engine.api.read_handlers import QueryResult
from custom_memory_engine.api.runtime import Receipt, Runtime
from custom_memory_engine.api.wiring import wire_engine
from custom_memory_engine.grounding.sources import canonical_hash
from custom_memory_engine.integrations.openai_compatible import ChatClient, OpenAiCompatibleExtractor
from custom_memory_engine.integrations.wire import MAX_COOLDOWN_SECONDS
from custom_memory_engine.queue.worker import MAX_ATTEMPTS
from custom_memory_engine.scope.provenance import VisibleReference
from custom_memory_engine.worker import run_once
from tests.integration.test_api_wiring_structure import caller
from tests.integration.test_contextual_worker_db import NEW, OLD, VERSION
from tests.integration.test_migration_m1 import database  # noqa: F401
from tests.integration.test_worker_loop_db import T0, world
from tests.test_preference_language import proposal

pytestmark = pytest.mark.integration


async def test_a_due_retry_recovers_the_change_with_its_original_source_and_episodes(database):  # noqa: F811
    async with world(database) as w:
        await w.worker.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(w.schema)))
        scope = "/u/alice/"
        engine = wire_engine(Runtime(w.worker, w.role, w.schema))
        seen = []

        def reply(request):
            w.spy.mark("extract")
            prompt = json.loads(request.content)["messages"][-1]["content"]
            text, _, offers = prompt.partition("TURN:\n")[2].partition(
                "\n\nCurrent self-preference options (context only):\n"
            )
            seen.append(text)
            if seen == [OLD, NEW]:
                return httpx.Response(429, headers={"Retry-After": "9"}, text="private refusal")
            target = None
            if text == NEW:
                offer = json.loads(offers)
                assert offer["literal"] == OLD
                target = {"handle": offer["handle"], "relation": "update", "claim_index": 0}
            body = {"claims": [proposal(text, "current_default", target=target)]}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(body)}}]})

        client = ChatClient("http://offline.invalid", "fixture", "local", transport=httpx.MockTransport(reply))
        settings = w.settings(
            extractor=OpenAiCompatibleExtractor(client, prompt_version=VERSION), contextual_preference_extraction=True
        )

        async def episode(turn_id, text, sequence):
            await w.turn(turn_id, text, sequence)
            when = T0 + timedelta(hours=sequence)
            await w.owner.execute("UPDATE turn SET occurred_at=%s WHERE id=%s", (when, turn_id))
            receipt = await engine.call(
                caller("alice", "B"),
                "ingest_episode",
                {
                    "scope": scope,
                    "content": text,
                    "source": {"type": "turn", "ref": turn_id, "span": text, "content_hash": canonical_hash(text)},
                    "event_time": when.isoformat(),
                    "idempotency_key": turn_id,
                },
            )
            assert isinstance(receipt, Receipt)
            return receipt.id

        async def check_recall(expected, source, episodes):
            page = await engine.call(caller("alice"), "query", {"request": {"scope": scope, "mode": "current_state"}})
            assert isinstance(page, QueryResult)
            (claim,) = [item for item in page.facts if item.kind == "claim"]
            assert claim.content == expected
            assert claim.provenance == (VisibleReference(source, scope, "turn", "primary"),)
            assert {item.artifact_id for item in page.facts if item.kind == "episode"} == episodes

        try:
            seed = await episode("seed", OLD, 1)
            assert await run_once(w.worker, "alice", settings) == "done:job-seed"
            change = await episode("change", NEW, 2)
            snapshots = "SELECT id,content,event_range,recorded_range FROM memory_version ORDER BY id"
            prior = await w.rows(snapshots)
            ((before,),) = await w.rows("SELECT clock_timestamp()")
            with capture_logs() as events:
                assert await run_once(w.worker, "alice", settings) == "idle:job-change"
            (failure,) = [e for e in events if e["event"] == "slow_lane_job_failed"]
            assert (failure["error_code"], failure["delay_seconds"]) == ("model_http_429", 9)
            assert "private refusal" not in repr(events)
            assert await run_once(w.worker, "alice", settings) == "idle"
            assert seen == [OLD, NEW]
            assert await w.rows(snapshots) == prior
            await check_recall(OLD, "seed", {seed, change})
            ((status, attempts, due, remaining),) = await w.rows(
                "SELECT status, attempts, next_run_at, next_run_at-clock_timestamp() FROM job WHERE id='job-change'"
            )
            assert (status, attempts) == ("queued", 1)
            assert due >= before + timedelta(seconds=9) and remaining > timedelta(0)
            await asyncio.sleep(remaining.total_seconds())
            assert await run_once(w.worker, "alice", settings) == "done:job-change"
            assert await run_once(w.worker, "alice", settings) == "idle"
            await check_recall(NEW, "change", {seed, change})
            assert await w.rows("SELECT count(*) FROM memory_version WHERE kind='episode'") == [(2,)]
            assert await w.rows("SELECT status, attempts FROM job WHERE id='job-change'") == [("done", 2)]
            assert seen == [OLD, NEW, NEW] and w.spy.states == ["extract:idle"] * 3
        finally:
            await client.aclose()


@pytest.mark.parametrize("attempts,seconds", [(MAX_ATTEMPTS - 1, 60), (0, MAX_COOLDOWN_SECONDS + 1)])
async def test_a_provider_delay_cannot_extend_the_attempt_budget_or_overflow_the_queue(database, attempts, seconds):  # noqa: F811
    async with world(database) as w:
        await w.turn("change", NEW, 1)
        await w.owner.execute("UPDATE job SET attempts=%s WHERE id='job-change'", (attempts,))

        def reply(request):
            w.spy.mark("extract")
            return httpx.Response(503, headers={"Retry-After": str(seconds)})

        client = ChatClient("http://offline.invalid", "fixture", "local", transport=httpx.MockTransport(reply))
        settings = w.settings(extractor=OpenAiCompatibleExtractor(client))
        try:
            assert await run_once(w.worker, "alice", settings) == "dead_letter:job-change"
            assert await run_once(w.worker, "alice", settings) == "idle"
            assert await w.rows("SELECT status, attempts FROM job") == [("dead_letter", attempts + 1)]
            assert w.spy.states == ["extract:idle"]
        finally:
            await client.aclose()

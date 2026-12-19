"""Development operator-to-engine replay, including grounded user-turn checks on the actual write."""

import json
from collections.abc import Mapping
from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

import httpx
import pytest

from chronamind_cognition.candidates import Method, Predicate
from chronamind_cognition.pipeline import (
    CheckContradiction,
    Discover,
    UpdateFacet,
    VerificationSplit,
    Verify,
    run_reflection_pipeline,
)
from chronamind_cognition.provider import SemanticProvider
from chronamind_cognition.scheduler import ReflectionLimits, ReflectionQueue
from custom_memory_engine.api.entry import CallerContext
from custom_memory_engine.api.read_handlers import Artifact
from custom_memory_engine.engine.cost import CostReport
from custom_memory_engine.engine.statistics import ArtifactStats
from custom_memory_engine.integrations.openai_compatible import ChatClient
from tests.integration.test_api_wiring_lifecycle_db import (
    INHERITED,
    INHERITED_ID,
    PERSONA_HASH,
    caller,
    grounded,
    inferred,
    world,
)
from tests.integration.test_api_wiring_structure import T0, database  # noqa: F401
from tests.integration.test_facet_ledger_db import observed_turn
from tests.test_cognition_candidates import _Embedding
from tests.test_reflection_scheduler import BLOCKS

pytestmark = pytest.mark.integration
RELATION = Predicate(context="I review changes", outcome="I take notes")
SENTENCE = "When I review changes, I take notes."


def _wire(request: httpx.Request, relation: Predicate = RELATION) -> httpx.Response:
    body = json.loads(request.content)
    if "temperature" in body:
        return httpx.Response(400, json={"error": {"message": "unsupported temperature"}})
    data = json.loads(body["messages"][1]["content"])
    answer = (
        {"predicate": relation.model_dump()} if "passages" in data else {"state": "support", "quote": data["passage"]}
    )
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": json.dumps(answer)}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3},
        },
    )


@pytest.mark.parametrize(
    ("relation", "first", "second", "writes", "flush_failure"),
    [
        (RELATION, SENTENCE, SENTENCE, True, None),
        (RELATION, SENTENCE, "I take notes when I review changes.", True, None),
        (RELATION, SENTENCE, "عندما I review changes، I take notes.", True, None),
        (
            Predicate(context="أراجع التغييرات", outcome="أدوّن ملاحظاتي"),
            "عندما أراجع التغييرات، أدوّن ملاحظاتي.",
            "كلما أراجع التغييرات، أدوّن ملاحظاتي.",
            True,
            None,
        ),
        (RELATION, SENTENCE, "My manager said I take notes.", False, None),
        (RELATION, SENTENCE, SENTENCE, True, "before"),
        (RELATION, SENTENCE, SENTENCE, True, "after"),
    ],
)
async def test_public_discovery_submits_an_inference_only_when_the_turns_ground_the_relation(
    database,  # noqa: F811
    relation,
    first,
    second,
    writes,
    flush_failure,
):
    ctx = caller("alice", "B")
    dsn = database[0].database_url.get_secret_value()
    queue_name = "discover-" + uuid4().hex[:8]
    queue = ReflectionQueue(dsn, ReflectionLimits(8, 2, 10, 1, 8, 1, 32), queue_name=queue_name)
    async with world(database) as (conn, engine, _):
        sources = []
        for i, text in enumerate([first, second], 2):
            sources.append(await observed_turn(conn, engine, i, "", sentence=text))
        await conn.execute("SELECT set_config('app.clock', '', false)")
        work = Discover(
            operation="inference",
            anchor=sources[0],
            method_family=INHERITED,
            blocks=BLOCKS[:1],
            method=Method(INHERITED_ID, "1", PERSONA_HASH),
            window_start=T0 - timedelta(minutes=1),
            window_end=T0 + timedelta(days=1),
        )

        client = ChatClient(
            base_url="http://development",
            api_key="test",
            model="fixture",
            transport=httpx.MockTransport(lambda request: _wire(request, relation)),
        )

        inference_calls = 0
        delivered_batches = []
        fail = flush_failure

        class InjectedFailure:
            async def call(self, ctx: CallerContext, operation: str, arguments: Mapping[str, object]) -> object:
                nonlocal inference_calls, fail
                if operation == "infer":
                    inference_calls += 1
                if operation == "cost" and ctx.cognition_events:
                    delivered_batches.append(ctx.cognition_events)
                    failure, fail = fail, None
                    if failure == "before":
                        raise ConnectionError
                    result = await engine.call(ctx, operation, arguments)
                    if failure == "after":
                        raise ConnectionError
                    return result
                return await engine.call(ctx, operation, arguments)

        async def run():
            return await run_reflection_pipeline(
                InjectedFailure(),
                ctx,
                work,
                queue=ReflectionQueue(dsn, queue.limits, queue_name=queue_name),
                clock=lambda: 0,
                embedder=_Embedding(),
                provider=SemanticProvider(client),
            )

        result = await run()
        if writes:
            assert result.state == ("accounting_pending" if flush_failure else "completed")
            row = await engine.call(ctx, "get", {"artifact_id": result.artifact_id})
            assert isinstance(row, Artifact)
            assert (row.channel, row.lifecycle, row.content) == ("hypotheses", "inferred", relation.statement)
            stats = await engine.call(ctx, "stats", {"artifact_id": result.artifact_id})
            assert isinstance(stats, ArtifactStats)
            assert (stats.support_count, stats.opportunity_count) == (2, 2)
        else:
            assert (result.state, result.artifact_id) == ("suppressed", None)
        assert (await run()).state == "duplicate"
        if flush_failure:
            assert inference_calls == 1
            assert len(delivered_batches) == 2 and delivered_batches[0] == delivered_batches[1]
        await client.aclose()
        report = await engine.call(ctx, "cost", {})
        assert isinstance(report, CostReport) and report.cognition is not None
        dims = {(row.operation, row.outcome): row for row in report.cognition.dimensions}
        if flush_failure:
            measured = [
                row for row in report.cognition.dimensions if row.operation != sha256(b"infer_relation").hexdigest()
            ]
            assert sum(row.events for row in measured) == len(delivered_batches[0])
        assert dims["propose", "failure"].unknown_usage == 1
        assert dims["propose", "success"].retries == 1
        scores = dims[sha256(b"score").hexdigest(), "success"]
        assert (scores.input_tokens, scores.output_tokens) == (14, 6)
        assert report.cognition.to_dict()["effects"] == int(writes)
        other = await engine.call(caller("bob", "B"), "cost", {})
        assert isinstance(other, CostReport) and other.cognition is not None and not other.cognition.dimensions


async def test_development_notification_refutes_the_inference_through_the_scheduler(database):  # noqa: F811
    ctx = caller("alice", "B")
    dsn = database[0].database_url.get_secret_value()
    queue = ReflectionQueue(dsn, ReflectionLimits(8, 2, 10, 1, 8, 1, 32), queue_name="watcher-" + uuid4().hex[:8])
    async with world(database) as (conn, engine, _):
        await inferred(conn, "target")
        await grounded(conn, "evidence", content="A later observation")
        edge = await engine.call(caller("alice"), "link", {"from": "evidence", "to": "target", "type": "contradicts"})
        assert isinstance(edge, str)
        work = CheckContradiction(
            operation="watcher", anchor="target", method_family=INHERITED, association_id=edge, blocks=BLOCKS[:1]
        )
        result = await run_reflection_pipeline(engine, ctx, work, queue=queue, clock=lambda: 0)
        assert (result.state, result.effect, result.artifact_id) == ("completed", "refute", "target")
        row = await engine.call(ctx, "stats", {"artifact_id": "target"})
        assert isinstance(row, ArtifactStats)
        assert row.lifecycle == "retired"


async def test_scheduled_facet_inference_and_unsubstantiated_verification(database):  # noqa: F811
    ctx = caller("alice", "B")
    dsn = database[0].database_url.get_secret_value()
    queue = ReflectionQueue(dsn, ReflectionLimits(4, 2, 30, 1, 256, 1, 32), queue_name="facet-" + uuid4().hex[:8])
    async with world(database) as (conn, engine, _):
        sources = tuple([await observed_turn(conn, engine, i, "blue") for i in (0, 1)])
        await conn.execute("SELECT set_config('app.clock', '', false)")
        work = UpdateFacet(
            operation="facet",
            anchor=sources[0],
            method_family=INHERITED,
            method=Method(INHERITED_ID, "1", PERSONA_HASH),
            slot="context_0",
            source_ids=sources,
            blocks=BLOCKS[:1],
        )
        result = await run_reflection_pipeline(engine, ctx, work, queue=queue, clock=lambda: 0)
        assert result.state == "completed" and result.artifact_id
        stats = await engine.call(ctx, "stats", {"artifact_id": result.artifact_id})
        assert isinstance(stats, ArtifactStats) and stats.predicate_key and stats.method_family
        split = VerificationSplit(
            held_out_split_id="dev-followup",
            negative_control_slice_id="dev-control",
            support_window=(T0, T0 + timedelta(days=1)),
            held_out_window=(T0 + timedelta(days=2), T0 + timedelta(days=3)),
            support_context_key="first",
            held_out_context_key="second",
            support_artifact_ids=sources,
            held_out_artifact_ids=("absent-heldout",),
            negative_control_artifact_ids=("absent-control",),
        )
        verify = Verify(
            operation="verification",
            anchor=result.artifact_id,
            method_family=stats.method_family,
            predicate_key=stats.predicate_key,
            blocks=BLOCKS,
            split=split,
        )
        renamed = verify.model_copy(update={"method_family": "invented"})
        assert (await run_reflection_pipeline(engine, ctx, renamed, queue=queue, clock=lambda: 0)).state == "invalid"
        assert (await run_reflection_pipeline(engine, ctx, verify, queue=queue, clock=lambda: 0)).state == "suppressed"
        current = await engine.call(ctx, "get", {"artifact_id": result.artifact_id})
        assert isinstance(current, Artifact) and current.channel == "hypotheses"

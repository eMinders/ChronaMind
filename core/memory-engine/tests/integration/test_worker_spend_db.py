"""Real restricted-role accounting and public fast lane, offline provider."""

import json
from decimal import Decimal
from hashlib import sha256

import httpx
import pytest
from psycopg import sql
from structlog.testing import capture_logs

from custom_memory_engine.api.runtime import Receipt, Runtime
from custom_memory_engine.api.wiring import wire_engine
from custom_memory_engine.engine import cost_accounting
from custom_memory_engine.engine.cost_accounting import CostEvent, CostLedger
from custom_memory_engine.integrations.openai_compatible import (
    ChatClient,
    OpenAiCompatibleAdjudicator,
    OpenAiCompatibleExtractor,
)
from custom_memory_engine.worker import run_once
from custom_memory_engine.worker.spend import SpendPolicy
from tests.integration.test_api_wiring_structure import caller
from tests.integration.test_migration_m1 import database  # noqa: F401
from tests.integration.test_worker_loop_db import T0, Embedder, world

pytestmark = pytest.mark.integration


def response(body, inputs=10):
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": json.dumps(body)}}],
            "usage": {"prompt_tokens": inputs, "completion_tokens": 2},
        },
    )


async def test_unrelated_incomplete_cost_rows_do_not_block_worker_admission(database):  # noqa: F811
    async with world(database) as w:
        ledger = CostLedger(w.owner, schema_name=w.schema)
        await ledger.record(
            "alice",
            CostEvent(
                operation_id="tier-b-operation",
                idempotency_key="tier-b-idempotency",
                operation="infer_facet",
                provider="cognition",
                model="local",
                configuration_id="development",
                attempt=1,
                outcome="success",
            ),
        )
        pending = CostEvent(
            operation_id="worker-operation",
            idempotency_key="worker-idempotency",
            operation="semantic_extraction",
            provider="fixture",
            model="local",
            configuration_id="worker_v1",
            attempt=1,
            outcome="failure",
            embedding_tokens=0,
        )
        admitted = await ledger.reserve("alice", pending, tokens=10, token_cap=100, usd=None, usd_cap=None)
        await w.owner.commit()
        assert admitted


@pytest.mark.parametrize("cap_kind", ["tokens", "usd"])
async def test_typed_inference_eviction_cannot_forget_worker_spend(database, monkeypatch, cap_kind):  # noqa: F811
    monkeypatch.setattr(cost_accounting, "CAPACITY", 2)
    async with world(database) as w:
        ledger = CostLedger(w.owner, schema_name=w.schema)
        await ledger.record(
            "alice",
            CostEvent(
                operation_id="worker-charge",
                idempotency_key="worker-charge-idem",
                operation="semantic_extraction",
                provider="fixture",
                model="local",
                configuration_id="worker_v1",
                attempt=1,
                outcome="success",
                input_tokens=90,
                output_tokens=0,
                embedding_tokens=0,
                cost_usd=Decimal("0.90"),
            ),
        )
        for index in range(2):
            await ledger.record(
                "alice",
                CostEvent(
                    operation_id=f"typed-operation-{index}",
                    idempotency_key=f"typed-idempotency-{index}",
                    operation="infer_facet",
                    provider="cognition",
                    model="local",
                    configuration_id="development",
                    attempt=1,
                    outcome="success",
                ),
            )

        cursor = await w.owner.execute(
            sql.SQL("SELECT count(*) FROM {} WHERE user_id=%s AND configuration_id=%s").format(ledger.table),
            ("alice", sha256(b"worker_v1").digest()),
        )
        assert await cursor.fetchone() == (0,)
        pending = CostEvent(
            operation_id=f"worker-pending-{cap_kind}",
            idempotency_key=f"worker-pending-idem-{cap_kind}",
            operation="semantic_extraction",
            provider="fixture",
            model="local",
            configuration_id="worker_v1",
            attempt=1,
            outcome="failure",
            embedding_tokens=0,
            cost_usd=Decimal("0.10") if cap_kind == "usd" else None,
        )
        admitted = await ledger.reserve(
            "alice",
            pending,
            tokens=10,
            token_cap=100 if cap_kind == "tokens" else None,
            usd=Decimal("0.10") if cap_kind == "usd" else None,
            usd_cap=Decimal("1.00") if cap_kind == "usd" else None,
        )
        await w.owner.commit()
        assert not admitted, f"{cap_kind} cap must fail closed after worker spend is evicted by typed inference"


async def test_worker_settles_extraction_and_adjudication_outside_transactions(database):  # noqa: F811
    async with world(database) as w:
        turns = ["I live in Munich", "I live in Berlin"]
        replies = iter(
            [
                {"claims": [{"content": text, "quote": text, "semantic_slot": "residence", "cardinality": "single"}]}
                for text in turns
            ]
            + [{"relations": []}]
        )

        def send(request):
            w.spy.mark("post")
            return response(next(replies))

        client = ChatClient("http://offline.invalid", "fixture", "local", transport=httpx.MockTransport(send))
        settings = w.settings(
            extractor=OpenAiCompatibleExtractor(client),
            adjudicator=OpenAiCompatibleAdjudicator(client),
            embedder=Embedder(w.spy, {}),
            spend=SpendPolicy(tokens=100000, usd_per_million=Decimal(2)),
        )
        try:
            for n, text in enumerate(turns):
                await w.turn(f"t{n}", text, n)
                assert (await run_once(w.worker, "alice", settings)).startswith("done:")
        finally:
            await client.aclose()
        assert w.spy.states.count("post:idle") == 3
        rows = await w.rows(
            "SELECT operation,input_tokens,output_tokens,cost_usd,outcome FROM cost_event ORDER BY recorded_at"
        )
        assert rows == [
            (sha256(op.encode()).hexdigest(), 10, 2, Decimal("0.000024"), "success")
            for op in ["semantic_extraction", "semantic_extraction", "semantic_adjudication"]
        ]


@pytest.mark.parametrize(
    "policy", [SpendPolicy(tokens=100000), SpendPolicy(usd=Decimal("0.1"), usd_per_million=Decimal(1))]
)
async def test_exhaustion_is_tenant_local_and_fast_lane_remains_available(database, policy):  # noqa: F811
    async with world(database) as w:
        await w.owner.execute("INSERT INTO app_user VALUES ('bob','ext-bob',%s)", (T0,))
        await w.owner.commit()
        await w.worker.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(w.schema)))
        engine = wire_engine(Runtime(w.worker, w.role, w.schema), enqueue_extraction=True)

        def send(request):
            w.spy.mark("post")
            return response({"claims": []}, 99998)

        client = ChatClient("http://offline.invalid", "fixture", "local", transport=httpx.MockTransport(send))
        settings = w.settings(extractor=OpenAiCompatibleExtractor(client), spend=policy)
        try:
            for user, seq in [("alice", 0), ("alice", 1), ("bob", 0)]:
                receipt = await engine.call(
                    caller(user, "B"),
                    "ingest_turn",
                    {
                        "scope": f"/u/{user}/",
                        "session_ref": "chat",
                        "sequence_no": seq,
                        "role": "user",
                        "content": "I live in Berlin",
                        "event_time": T0.isoformat(),
                        "idempotency_key": f"turn:{seq}",
                    },
                )
                assert isinstance(receipt, Receipt) and receipt.effect == "observed"
                with capture_logs() as events:
                    outcome = await run_once(w.worker, user, settings)
                if seq == 1:
                    assert outcome.startswith("dead_letter:")
                    assert any(e.get("error_code") == "resource_limit" for e in events)
                else:
                    assert outcome.startswith("done:")
        finally:
            await client.aclose()
        assert w.spy.states == ["post:idle", "post:idle"]


async def test_inflight_and_unknown_usage_block_new_spend(database):  # noqa: F811
    async with world(database) as w:

        async def blocked(name, sequence):
            await w.turn(name, "I live in Munich", sequence)
            with capture_logs() as events:
                assert await run_once(w.worker, "alice", settings) == f"dead_letter:job-{name}"
            assert any(e.get("error_code") == "resource_limit" for e in events)

        async def send(request):
            w.spy.mark("post")
            assert len(w.spy.states) == 1
            # A competing job while the first request is awaiting its response sees the committed reservation.
            assert await w.rows("SELECT outcome,input_tokens FROM cost_event") == [("failure", None)]
            await blocked("during", 1)
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"claims": []}'}}]})

        client = ChatClient("http://offline.invalid", "fixture", "local", transport=httpx.MockTransport(send))
        settings = w.settings(extractor=OpenAiCompatibleExtractor(client), spend=SpendPolicy(tokens=100000))
        try:
            await w.turn("initial", "I live in Berlin", 0)
            assert await run_once(w.worker, "alice", settings) == "done:job-initial"
            assert await w.rows("SELECT outcome,input_tokens FROM cost_event") == [("success", None)]
            await blocked("after", 2)
        finally:
            await client.aclose()
        assert w.spy.states == ["post:idle"]

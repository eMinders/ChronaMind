"""Physical completions remain billable even when structured decoding fails."""

from contextlib import asynccontextmanager
from decimal import Decimal
from unittest.mock import AsyncMock

import httpx
import pytest

from custom_memory_engine.engine.cost_accounting import CostLedger
from custom_memory_engine.integrations.anthropic_messages import MessagesClient
from custom_memory_engine.integrations.attempts import llm_admission
from custom_memory_engine.integrations.openai_compatible import ChatClient
from custom_memory_engine.integrations.wire import ModelError
from custom_memory_engine.worker.spend import SpendPolicy, measure


@pytest.mark.parametrize("stage", ["semantic_extraction", "semantic_adjudication"])
@pytest.mark.parametrize("implementation", [ChatClient, MessagesClient])
async def test_malformed_completion_is_metered_once(stage, implementation):
    costs = AsyncMock(spec=CostLedger)

    @asynccontextmanager
    async def ledger():
        yield costs

    def send(request):
        return httpx.Response(
            200,
            json={
                "usage": {"input_tokens": 8, "output_tokens": 2},
                "choices": [{"message": {"content": "invalid"}}],
                "content": [{"type": "text", "text": "invalid"}],
            },
        )

    client = implementation("http://offline.invalid", "fixture", "local", transport=httpx.MockTransport(send))
    try:
        with pytest.raises(ModelError), measure(ledger, SpendPolicy(usd_per_million=Decimal(2)), "alice", stage):
            await client.complete_json([])
    finally:
        await client.aclose()
    assert llm_admission.get() is None
    costs.record.assert_awaited_once()
    user, event = costs.record.await_args.args
    assert (user, event.operation, event.input_tokens, event.output_tokens) == ("alice", stage, 8, 2)
    assert event.cost_usd == Decimal("0.00002")


@pytest.mark.parametrize(
    "env",
    [
        {"CME_LLM_DAILY_TOKENS": "-1"},
        {"CME_LLM_DAILY_USD": "1"},
        {"CME_LLM_DAILY_USD": "NaN"},
        {"CME_LLM_USD_PER_MILLION": "Infinity"},
        {"CME_LLM_USD_PER_MILLION": "0"},
    ],
)
def test_bad_spend_configuration_stops_startup(env):
    with pytest.raises(ValueError, match="^cme_llm_"):
        SpendPolicy.from_environment(env)


async def test_ledger_failure_does_not_replace_successful_response():
    costs = AsyncMock(spec=CostLedger)
    costs.record.side_effect = RuntimeError("ledger unavailable")

    @asynccontextmanager
    async def ledger():
        yield costs

    def send(request):
        return httpx.Response(
            200,
            json={
                "usage": {"input_tokens": 3, "output_tokens": 1},
                "choices": [{"message": {"content": "ok"}}],
            },
        )

    client = ChatClient("http://offline.invalid", "fixture", "local", transport=httpx.MockTransport(send))
    try:
        with measure(ledger, SpendPolicy(usd_per_million=Decimal(2)), "alice", "semantic_extraction"):
            completion = await client.complete([])
    finally:
        await client.aclose()
    assert completion.text == "ok"
    costs.record.assert_awaited_once()


async def test_capped_ledger_failure_does_not_replace_successful_response():
    costs = AsyncMock(spec=CostLedger)
    costs.reserve.return_value = True
    costs.settle.side_effect = RuntimeError("ledger unavailable")

    @asynccontextmanager
    async def ledger():
        yield costs

    def send(request):
        return httpx.Response(
            200,
            json={
                "usage": {"input_tokens": 3, "output_tokens": 1},
                "choices": [{"message": {"content": "ok"}}],
            },
        )

    client = ChatClient("http://offline.invalid", "fixture", "local", transport=httpx.MockTransport(send))
    try:
        with measure(ledger, SpendPolicy(tokens=100), "alice", "semantic_extraction"):
            completion = await client.complete([])
    finally:
        await client.aclose()
    assert completion.text == "ok"
    costs.reserve.assert_awaited_once()
    costs.settle.assert_awaited_once()

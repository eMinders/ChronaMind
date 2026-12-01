"""Exercise the retry boundary with invented HTTP responses only."""

import httpx
import pytest

from custom_memory_engine.integrations.attempts import observer
from custom_memory_engine.integrations.openai_compatible import ChatClient
from evaluation.pilot.w5_dev_meter import metered_attempt, observe_provider_attempts


@pytest.mark.asyncio
async def test_one_semantic_call_records_both_physical_request_ids_and_charged_failure():
    responses = iter(
        [
            httpx.Response(
                400,
                headers={"request-id": "toy-failure"},
                json={"error": {"message": "temperature"}, "usage": {"prompt_tokens": 2, "completion_tokens": 0}},
            ),
            httpx.Response(
                200,
                headers={"x-request-id": "toy-answer"},
                json={
                    "choices": [{"message": {"content": "{}"}}],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2},
                },
            ),
        ]
    )
    client = ChatClient(
        "https://invented.invalid", "toy", "toy", transport=httpx.MockTransport(lambda _: next(responses))
    )
    local = []
    outer = []
    previous = observer.get()
    try:
        with observe_provider_attempts(outer.append), observe_provider_attempts(local.append):
            assert await client.complete_json([{"role": "user", "content": "invented"}]) == {}
    finally:
        await client.aclose()
    assert observer.get() is previous
    assert local == outer
    rows = [metered_attempt(u, "proposal", extra_usd=0.0) for u in local]
    assert [(a.receipt, a.outcome, a.input_tokens, a.output_tokens) for a in rows] == [
        ("toy-failure", "failed", 2, 0),
        ("toy-answer", "complete", 3, 2),
    ]


@pytest.mark.asyncio
async def test_transport_failure_stays_unresolved_in_the_attempt_log():
    def timeout(request):
        raise httpx.ReadTimeout("invented", request=request)

    client = ChatClient(
        "https://invented.invalid", "toy", "toy", max_attempts=1, transport=httpx.MockTransport(timeout)
    )
    attempts = []
    try:
        with observe_provider_attempts(attempts.append), pytest.raises(httpx.ReadTimeout):
            await client.complete([])
    finally:
        await client.aclose()
    assert len(attempts) == 1 and not attempts[0].success
    with pytest.raises(ValueError, match="unresolved_provider_attempt"):
        metered_attempt(attempts[0], "verification", extra_usd=0.0)

"""Both structured protocols honor provider cooldowns at the physical request boundary."""

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from structlog.testing import capture_logs

from custom_memory_engine.integrations import wire
from custom_memory_engine.integrations.anthropic_messages import MessagesClient
from custom_memory_engine.integrations.attempts import AttemptUsage, llm_admission, observer
from custom_memory_engine.integrations.openai_compatible import ChatClient
from custom_memory_engine.integrations.wire import (
    MAX_COOLDOWN_SECONDS,
    ModelError,
    ProviderCircuit,
    ProviderStatusError,
)


class Meter:
    def __init__(self) -> None:
        self.reservations = 0
        self.finished: list[AttemptUsage] = []

    def reserve(self) -> Callable[[AttemptUsage], None]:
        self.reservations += 1
        return self.finished.append


@pytest.mark.parametrize("implementation", [ChatClient, MessagesClient])
async def test_parameter_adaptation_keeps_physical_attempt_number(implementation):
    attempts = []

    async def admit(_route, _payload, attempt):
        attempts.append(attempt)

        async def finish(_usage):
            return None

        return finish

    def send(request):
        payload = json.loads(request.content)
        if "temperature" in payload:
            return httpx.Response(400, json={"error": {"message": "Omit temperature for this model."}})
        if implementation is ChatClient:
            return httpx.Response(
                200,
                json={
                    "model": "local",
                    "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                },
            )
        return httpx.Response(
            200,
            json={"model": "local", "content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 1}},
        )

    client = implementation("http://offline.invalid", "fixture", "local", transport=httpx.MockTransport(send))
    token = llm_admission.set(admit)
    try:
        await client.complete([])
    finally:
        llm_admission.reset(token)
        await client.aclose()

    assert attempts == [1, 2]


@pytest.mark.parametrize("implementation", [ChatClient, MessagesClient])
@pytest.mark.parametrize("status", [429, 503, 599])
async def test_circuit_defers_calls_and_recovers_after_cooldown(implementation, status, monkeypatch):
    clock = Mock()
    clock.monotonic.return_value = 100
    monkeypatch.setattr(wire, "time", clock)
    calls = []

    def send(request):
        calls.append(request)
        return (
            httpx.Response(status, headers={"Retry-After": "45"}) if len(calls) <= 3 else httpx.Response(200, json={})
        )

    client = implementation(
        "http://offline.invalid", "fixture", "local", max_attempts=1, transport=httpx.MockTransport(send)
    )
    try:
        for _ in range(2):
            with pytest.raises(ProviderStatusError):
                await client.complete([])
        with pytest.raises(wire.CircuitOpenError) as opened:
            await client.complete([])
        assert opened.value.retry_after_seconds == 45
        clock.monotonic.return_value = 144
        with pytest.raises(wire.CircuitOpenError):
            await client.complete([])
        assert len(calls) == 3
        clock.monotonic.return_value = 145
        await client.complete([])
        await client.complete([])
        assert len(calls) == 5
    finally:
        await client.aclose()


@pytest.mark.parametrize("implementation", [ChatClient, MessagesClient])
@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize(
    "header,wait",
    [
        ("5", 5),
        ("-12", 2),
        ("invalid", 2),
        ("Fri, 01 Jan 2094 00:00:00 GMT private", 2),
        ("0", 2),
        ("", 2),
        ("Sun, 06 Nov 1994 08:49:37 GMT", 2),
    ],
)
async def test_only_physical_attempts_are_metered_during_short_backoff(
    implementation, status, header, wait, monkeypatch
):
    meter = Meter()
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    responses = iter(
        [
            httpx.Response(
                status, headers={"Retry-After": header}, json={"usage": {"input_tokens": 3, "output_tokens": 0}}
            ),
            httpx.Response(200, json={"usage": {"input_tokens": 4, "output_tokens": 1}}),
        ]
    )
    client = implementation(
        "http://offline.invalid", "fixture", "local", transport=httpx.MockTransport(lambda _: next(responses))
    )
    token = observer.set(meter)
    try:
        with capture_logs() as events:
            await client.complete([])
    finally:
        observer.reset(token)
        await client.aclose()
    sleep.assert_awaited_once_with(wait)
    assert [
        (e["code"], e["attempt"], e["delay_seconds"]) for e in events if e["event"] == "model_request_backoff"
    ] == [(f"model_http_{status}", 1, wait)]
    assert meter.reservations == 2
    assert [(u.success, u.input_tokens, u.output_tokens) for u in meter.finished] == [(False, 3, 0), (True, 4, 1)]


@pytest.mark.parametrize("implementation", [ChatClient, MessagesClient])
@pytest.mark.parametrize("header", ["00061", "http_date", "9" * 5000])
async def test_long_delays_return_one_content_free_http_failure_without_sleep(implementation, header, monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    expected = 61
    if header == "http_date":
        clock = Mock(wraps=datetime)
        clock.now.return_value = datetime(2026, 3, 10, 12, 0, 0, 750000, tzinfo=UTC)
        monkeypatch.setattr(wire, "datetime", clock)
        header = format_datetime(clock.now(UTC) + timedelta(seconds=61), usegmt=True)
    elif len(header) > 100:
        expected = MAX_COOLDOWN_SECONDS + 1
    meter = Meter()
    client = implementation(
        "http://offline.invalid",
        "fixture",
        "local",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(429, headers={"Retry-After": header}, text="private refusal")
        ),
    )
    token = observer.set(meter)
    try:
        with pytest.raises(httpx.HTTPStatusError, match="^model_http_429$") as raised:
            await client.complete([])
    finally:
        observer.reset(token)
        await client.aclose()
    sleep.assert_not_awaited()
    assert meter.reservations == len(meter.finished) == 1 and not meter.finished[0].success
    assert isinstance(raised.value, ProviderStatusError)
    assert raised.value.response.status_code == 429 and raised.value.retry_after_seconds == expected


@pytest.mark.parametrize("implementation", [ChatClient, MessagesClient])
@pytest.mark.parametrize("status", [401, 402, 403])
async def test_a_durable_refusal_with_retry_after_is_still_terminal(implementation, status):
    meter = Meter()
    client = implementation(
        "http://offline.invalid",
        "fixture",
        "local",
        transport=httpx.MockTransport(lambda _: httpx.Response(status, headers={"Retry-After": "99"})),
    )
    token = observer.set(meter)
    try:
        with pytest.raises(ModelError, match=f"^model_http_{status}$"):
            await client.complete([])
    finally:
        observer.reset(token)
        await client.aclose()
    assert meter.reservations == len(meter.finished) == 1 and not meter.finished[0].success


async def test_stale_response_after_probe_recovery_is_ignored(monkeypatch):
    circuit = ProviderCircuit()
    started = asyncio.Event()
    release = asyncio.Event()

    async def delayed_post(*args, **kwargs):
        started.set()
        await release.wait()
        return httpx.Response(200)

    monkeypatch.setattr(wire, "post", delayed_post)
    stale = asyncio.create_task(circuit.send(Mock(), "route", {"model": "local"}, 1))
    await started.wait()
    circuit.generation = 2
    circuit.failures = 0
    circuit.until = 0
    release.set()
    response = await stale
    assert response.status_code == 200
    assert circuit.generation == 2
    assert circuit.failures == 0
    assert circuit.until == 0

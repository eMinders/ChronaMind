"""The wire primitives both protocol clients share.

Both clients share the physical POST, retry policy, completion accounting and JSON parser.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

import httpx
import structlog
from tenacity import AsyncRetrying, RetryCallState, retry_if_exception, stop_after_attempt, wait_random_exponential

from custom_memory_engine.integrations.attempts import post
from custom_memory_engine.semantic.contracts import MAX_COOLDOWN_SECONDS, RETRYABLE_STATUS, RetryableModelFailure

logger = structlog.get_logger(__name__)
_INLINE_SECONDS = 8
_jitter = wait_random_exponential(multiplier=0.5, max=_INLINE_SECONDS)
_overload_jitter = wait_random_exponential(multiplier=2, min=2, max=_INLINE_SECONDS)


def retry_after_seconds(value: str) -> int:
    value = value.strip()
    if value.isascii() and value.isdecimal():
        digits = value.lstrip("0") or "0"
        if len(digits) > len(str(MAX_COOLDOWN_SECONDS)):
            return MAX_COOLDOWN_SECONDS + 1
        return min(int(digits), MAX_COOLDOWN_SECONDS + 1)
    # RFC 9110 HTTP-date includes two obsolete forms. Require the whole header to parse.
    for fmt in ("%a, %d %b %Y %H:%M:%S GMT", "%A, %d-%b-%y %H:%M:%S GMT", "%a %b %d %H:%M:%S %Y"):
        try:
            date = datetime.strptime(value, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
        seconds = math.ceil((date - datetime.now(UTC)).total_seconds())
        return min(MAX_COOLDOWN_SECONDS + 1, max(0, seconds))
    return 0


class ProviderStatusError(httpx.HTTPStatusError, RetryableModelFailure):
    """Transient provider response, also catchable by existing HTTP status handlers."""

    def __init__(self, response: httpx.Response) -> None:
        self.code = f"model_http_{response.status_code}"
        self.retry_after_seconds = retry_after_seconds(response.headers.get("Retry-After", ""))
        super().__init__(self.code, request=response.request, response=response)


class CircuitOpenError(RetryableModelFailure):
    code = "model_circuit_open"

    def __init__(self, remaining: float) -> None:
        super().__init__(self.code)
        self.retry_after_seconds = max(1, math.ceil(remaining))


@dataclass(slots=True)
class ProviderCircuit:
    """Shared within one gateway/event loop. Only one request probes an expired cooldown."""

    failures: int = 0
    until: float = 0
    probing: bool = False
    generation: int = 0

    async def send(
        self, client: httpx.AsyncClient, route: str, payload: Mapping[str, object], attempt: int
    ) -> httpx.Response:
        remaining = self.until - time.monotonic()
        if remaining > 0 or self.probing:
            raise CircuitOpenError(remaining)
        request_generation = self.generation
        probe = self.probing = bool(self.until)
        try:
            response = await post(client, route, payload, attempt=attempt)
        finally:
            if probe:
                self.probing = False
        # Responses from an earlier circuit generation cannot affect recovery.
        if request_generation != self.generation:
            return response
        if response.status_code == 429 or 500 <= response.status_code < 600:
            self.failures += 1
            if self.failures >= 3:
                delay = max(30, retry_after_seconds(response.headers.get("Retry-After", "")))
                self.generation += 1
                self.until = time.monotonic() + delay
                raise CircuitOpenError(delay)
        else:
            if probe:
                self.generation += 1
            self.failures = self.until = 0
        return response


class ModelError(RuntimeError):
    """A static code, never a fragment of the prompt or the response."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Completion:
    """One model call, with the accounting a deployment needs to cost it."""

    text: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    finish_reason: str = ""

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


def retryable(error: BaseException) -> bool:
    if isinstance(error, httpx.TransportError):
        return True
    if isinstance(error, ProviderStatusError) and error.retry_after_seconds > _INLINE_SECONDS:
        return False
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in RETRYABLE_STATUS
    return False


def _wait(state: RetryCallState) -> float:
    assert state.outcome is not None
    error = state.outcome.exception()
    if isinstance(error, ProviderStatusError):
        jitter = _overload_jitter if error.response.status_code in (429, 503) else _jitter
        return max(error.retry_after_seconds, jitter(state))
    return _jitter(state)


def _before_sleep(state: RetryCallState) -> None:
    assert state.outcome is not None and state.next_action is not None
    error = state.outcome.exception()
    logger.info(
        "model_request_backoff",
        code=error.code if isinstance(error, ProviderStatusError) else "model_transport_error",
        attempt=state.attempt_number,
        delay_seconds=state.next_action.sleep,
    )


async def post_with_backoff(
    client: httpx.AsyncClient,
    route: str,
    payload: Mapping[str, object],
    max_attempts: int,
    circuit: ProviderCircuit,
    *,
    attempt_offset: int = 0,
) -> tuple[httpx.Response, int]:
    """Reserve and meter each physical POST. Hand long cooldowns back to the caller immediately."""

    attempt = attempt_offset

    async def request() -> httpx.Response:
        nonlocal attempt
        attempt += 1
        response = await circuit.send(client, route, payload, attempt)
        if response.status_code in RETRYABLE_STATUS or 500 <= response.status_code < 600:
            raise ProviderStatusError(response)
        return response

    response = await AsyncRetrying(
        stop=stop_after_attempt(max_attempts),
        wait=_wait,
        before_sleep=_before_sleep,
        retry=retry_if_exception(retryable),
        reraise=True,
    )(request)
    return response, attempt


def parse_json_text(text: str) -> Any:
    """The one JSON parse both protocols use, so their failure modes are identical.

    A fenced block is tolerated because it is what models do, not because the contract allows it: the schema check
    downstream still decides whether the answer is usable, so stripping a fence cannot promote a bad answer. A brace
    scan recovers an object embedded in prose -- the same tolerance, no more.
    """
    body = text.strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        return json.loads(body or "null")
    except json.JSONDecodeError:
        start, end = body.find("{"), body.rfind("}")
        if 0 <= start < end:
            try:
                return json.loads(body[start : end + 1])
            except json.JSONDecodeError:
                pass
        raise ModelError("model_output_not_json") from None


@runtime_checkable
class ModelClient(Protocol):
    """What the extractor and the adjudicator need: a model name, one call, and a JSON call."""

    @property
    def model(self) -> str: ...

    async def complete(self, messages: Sequence[Mapping[str, str]], *, max_tokens: int = 2048) -> Completion: ...

    async def complete_json(self, messages: Sequence[Mapping[str, str]], *, max_tokens: int = 2048) -> Any: ...

    async def aclose(self) -> None: ...


__all__ = [
    "MAX_COOLDOWN_SECONDS",
    "RETRYABLE_STATUS",
    "Completion",
    "ModelClient",
    "ModelError",
    "ProviderStatusError",
    "parse_json_text",
    "post_with_backoff",
    "retryable",
]

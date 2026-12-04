"""The wire primitives both protocol clients share (``V2-D94``).

Both clients share the physical POST, retry policy, completion accounting and JSON parser.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

import httpx
import structlog
from tenacity import AsyncRetrying, RetryCallState, retry_if_exception, stop_after_attempt, wait_random_exponential

from custom_memory_engine.integrations.attempts import post
from custom_memory_engine.semantic.contracts import RETRYABLE_STATUS

logger = structlog.get_logger(__name__)
_INLINE_SECONDS = 8
# A larger instruction needs operator attention. Never shorten it and dispatch early.
MAX_COOLDOWN_SECONDS = 365 * 24 * 3600
_jitter = wait_random_exponential(multiplier=0.5, max=_INLINE_SECONDS)
_overload_jitter = wait_random_exponential(multiplier=2, min=2, max=_INLINE_SECONDS)


def _retry_after(value: str) -> int:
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


class ProviderStatusError(httpx.HTTPStatusError):
    """Transient provider response, also catchable by existing HTTP status handlers."""

    def __init__(self, response: httpx.Response) -> None:
        self.code = f"model_http_{response.status_code}"
        self.retry_after_seconds = _retry_after(response.headers.get("Retry-After", ""))
        super().__init__(self.code, request=response.request, response=response)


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
    client: httpx.AsyncClient, route: str, payload: Mapping[str, object], max_attempts: int
) -> httpx.Response:
    """Reserve and meter each physical POST. Hand long cooldowns back to the caller immediately."""

    async def request() -> httpx.Response:
        response = await post(client, route, payload)
        if response.status_code in RETRYABLE_STATUS:
            raise ProviderStatusError(response)
        return response

    return await AsyncRetrying(
        stop=stop_after_attempt(max_attempts),
        wait=_wait,
        before_sleep=_before_sleep,
        retry=retry_if_exception(retryable),
        reraise=True,
    )(request)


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

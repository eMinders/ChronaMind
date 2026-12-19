"""A deployment can observe each physical request, including transport and adaptation retries."""

from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from time import monotonic_ns
from typing import Protocol

import httpx
import structlog

logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class AttemptUsage:
    success: bool
    elapsed_ns: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    provider_request_id: str | None = None
    provider: str | None = None
    model: str | None = None


class AttemptObserver(Protocol):
    def reserve(self) -> Callable[[AttemptUsage], Awaitable[None] | None]: ...


observer: ContextVar[AttemptObserver | None] = ContextVar("cognition_attempt_observer", default=None)


def _tokens(raw: object) -> int | None:
    return raw if type(raw) is int and raw >= 0 else None


async def post(
    client: httpx.AsyncClient, route: str, payload: Mapping[str, object], *, gemini_embedding_model: str | None = None
) -> httpx.Response:
    active = observer.get()
    if active is None and gemini_embedding_model is None:
        return await client.post(route, json=payload)
    finish = active.reserve() if active is not None else None
    started = monotonic_ns()
    success = False
    inputs = outputs = request_id = None
    try:
        response = await client.post(route, json=payload)
        success = response.is_success
        request_id = response.headers.get("x-request-id") or response.headers.get("request-id")
        try:
            body = response.json()
            usage = body.get("usage") if isinstance(body, dict) else None
            if gemini_embedding_model is not None:
                metadata = body.get("usageMetadata") if isinstance(body, dict) else None
                if isinstance(metadata, dict):
                    inputs = _tokens(metadata.get("promptTokenCount"))
            elif isinstance(usage, dict):
                inputs = _tokens(usage.get("prompt_tokens", usage.get("input_tokens")))
                outputs = _tokens(usage.get("completion_tokens", usage.get("output_tokens")))
        except ValueError:
            pass
        return response
    finally:
        provider = None
        if gemini_embedding_model is not None:
            provider = "gemini"
            logger.info("embedding_request_usage", success=success, prompt_tokens=inputs)
        if finish is not None:
            pending = finish(
                AttemptUsage(
                    success, monotonic_ns() - started, inputs, outputs, request_id, provider, gemini_embedding_model
                )
            )
            if pending is not None:
                await pending

"""Text embeddings from Google's Generative Language batchEmbedContents endpoint."""

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import httpx
from tenacity import AsyncRetrying, RetryCallState, retry_if_exception, stop_after_attempt, wait_exponential

from custom_memory_engine.integrations.attempts import post
from custom_memory_engine.integrations.wire import ModelError, retry_after_seconds
from custom_memory_engine.semantic.contracts import RetryableModelFailure

DEFAULT_MODEL = "gemini-embedding-2"
DEFAULT_DIMENSIONS = 1024
BATCH_SIZE = 100
_MAX_INLINE_DELAY = 60
_backoff = wait_exponential(multiplier=2, max=16)


class _TransientFailure(RetryableModelFailure):
    def __init__(self, status: int, delay: int) -> None:
        self.code = f"embedding_http_{status}"
        self.retry_after_seconds = delay
        super().__init__(self.code)


def _wait(state: RetryCallState) -> float:
    assert state.outcome is not None
    failure = state.outcome.exception()
    assert isinstance(failure, _TransientFailure)
    return max(failure.retry_after_seconds, _backoff(state))


@dataclass(frozen=True, slots=True)
class GeminiEmbedder:
    api_key: str = field(repr=False)
    model: str = DEFAULT_MODEL
    dimensions: int = DEFAULT_DIMENSIONS
    transport: httpx.AsyncBaseTransport | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not self.api_key:
            raise ValueError("cme_gemini_api_key_required")
        if not self.api_key.isascii() or not self.api_key.isprintable() or any(c.isspace() for c in self.api_key):
            raise ValueError("cme_gemini_api_key_invalid")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", self.model):
            raise ValueError("cme_embedding_model_invalid")
        if type(self.dimensions) is not int or self.dimensions <= 0:
            raise ValueError("cme_embedding_dimensions_invalid")

    async def embed(self, texts: Sequence[str], *, query: bool = False) -> Sequence[Sequence[float]]:
        if not texts:
            return ()
        vectors = []
        async with httpx.AsyncClient(
            base_url="https://generativelanguage.googleapis.com/v1beta/",
            headers={"x-goog-api-key": self.api_key},
            transport=self.transport,
            timeout=httpx.Timeout(60, connect=10),
        ) as client:
            for start in range(0, len(texts), BATCH_SIZE):
                requests = [
                    {
                        "model": f"models/{self.model}",
                        "content": {"parts": [{"text": text}]},
                        "taskType": "RETRIEVAL_QUERY" if query else "RETRIEVAL_DOCUMENT",
                        "outputDimensionality": self.dimensions,
                    }
                    for text in texts[start : start + BATCH_SIZE]
                ]
                response = await AsyncRetrying(
                    stop=stop_after_attempt(4),
                    wait=_wait,
                    retry=retry_if_exception(
                        lambda e: isinstance(e, _TransientFailure) and e.retry_after_seconds <= _MAX_INLINE_DELAY
                    ),
                    reraise=True,
                )(self._post, client, {"requests": requests})
                vectors.extend(self._vectors(response, len(requests)))
        return vectors

    async def _post(self, client: httpx.AsyncClient, payload: Mapping[str, object]) -> httpx.Response:
        try:
            response = await post(
                client, f"models/{self.model}:batchEmbedContents", payload, gemini_embedding_model=self.model
            )
        except httpx.RequestError:
            raise ModelError("embedding_transport_error") from None
        status = response.status_code
        if status == 429 or 500 <= status < 600:
            raise _TransientFailure(status, retry_after_seconds(response.headers.get("Retry-After", "")))
        if not response.is_success:
            raise ModelError(f"embedding_http_{status}")
        return response

    def _vectors(self, response: httpx.Response, count: int) -> list[list[float]]:
        try:
            body = response.json()
        except ValueError:
            raise ModelError("embedding_response_invalid") from None
        embeddings = body.get("embeddings") if isinstance(body, dict) else None
        if not isinstance(embeddings, list) or len(embeddings) != count:
            raise ModelError("embedding_count_mismatch")
        vectors = []
        for embedding in embeddings:
            values = embedding.get("values") if isinstance(embedding, dict) else None
            if not isinstance(values, list) or len(values) != self.dimensions:
                raise ModelError("embedding_dimensions_mismatch")
            if any(type(v) not in (float, int) or not -1.00001 <= v <= 1.00001 for v in values):
                raise ModelError("embedding_vector_invalid")
            if not math.isclose(math.hypot(*values), 1.0, abs_tol=1e-5):
                raise ModelError("embedding_norm_mismatch")
            vectors.append(values)
        return vectors

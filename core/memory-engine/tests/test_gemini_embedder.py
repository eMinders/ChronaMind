"""Gemini wire contract, physical-request accounting and deployment settings."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from structlog.testing import capture_logs

from custom_memory_engine.api.entry import EntryError
from custom_memory_engine.host.service import embedder_from_environment
from custom_memory_engine.integrations.attempts import AttemptUsage, observer
from custom_memory_engine.integrations.gemini_embedder import GeminiEmbedder
from custom_memory_engine.integrations.onnx_embedder import OnnxEmbedder
from custom_memory_engine.integrations.wire import ModelError
from custom_memory_engine.semantic.contracts import Embedder, RetryableModelFailure
from custom_memory_engine.worker import settings_from_environment as worker_settings

KEY = "credential-canary"
GEMINI = {"CME_EMBEDDING_PROVIDER": "gemini", "CME_GEMINI_API_KEY": KEY}


class Meter:
    def __init__(self) -> None:
        self.finished: list[AttemptUsage] = []

    def reserve(self) -> Callable[[AttemptUsage], None]:
        return self.finished.append


@pytest.mark.parametrize("query,task_type", [(False, "RETRIEVAL_DOCUMENT"), (True, "RETRIEVAL_QUERY")])
async def test_batched_vectors_keep_input_order_and_each_request_records_its_usage(
    query: bool, task_type: str
) -> None:
    batches = []

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url == "https://generativelanguage.googleapis.com/v1beta/models/test-model:batchEmbedContents"
        assert request.headers["x-goog-api-key"] == KEY
        batch = json.loads(request.content)["requests"]
        indexes = []
        for item in batch:
            text = item["content"]["parts"][0]["text"]
            assert item == {
                "model": "models/test-model",
                "content": {"parts": [{"text": text}]},
                "taskType": task_type,
                "outputDimensionality": 103,
            }
            indexes.append(int(text))
        batches.append(indexes)
        return httpx.Response(
            200,
            json={
                "embeddings": [{"values": [int(i == index) for i in range(103)]} for index in indexes],
                "usageMetadata": {"promptTokenCount": len(indexes) * 2},
            },
        )

    embedder = GeminiEmbedder(KEY, "test-model", 103, httpx.MockTransport(reply))
    meter = Meter()
    token = observer.set(meter)
    try:
        with capture_logs() as events:
            assert await embedder.embed([]) == ()
            vectors = await embedder.embed([str(i) for i in range(103)], query=query)
    finally:
        observer.reset(token)
    assert batches == [list(range(100)), [100, 101, 102]]
    assert [vector.index(1) for vector in vectors] == list(range(103))
    assert [e["prompt_tokens"] for e in events] == [200, 6]
    assert [(a.provider, a.model, a.input_tokens) for a in meter.finished] == [
        ("gemini", "test-model", n) for n in (200, 6)
    ]


@pytest.mark.parametrize(
    "body,code",
    [
        ({"embeddings": []}, "embedding_count_mismatch"),
        ({"embeddings": [{"values": [1]}]}, "embedding_dimensions_mismatch"),
        ({"embeddings": [{"values": [0.6, 0.6]}]}, "embedding_norm_mismatch"),
        ({"embeddings": [{"values": [True, 0]}]}, "embedding_vector_invalid"),
        ({"embeddings": [{"values": [KEY, 0]}]}, "embedding_vector_invalid"),
    ],
)
async def test_malformed_vectors_are_refused_without_disclosing_response_values(body: dict, code: str) -> None:
    client = GeminiEmbedder(KEY, dimensions=2, transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body)))
    with pytest.raises(ModelError) as error:
        await client.embed(["doc"])
    assert str(error.value) == code
    assert KEY not in repr(client)


@pytest.mark.parametrize("status", [429, 500, 501, 503, 599])
async def test_retry_after_is_a_minimum_and_the_failed_request_is_metered(
    status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    responses = iter(
        [
            httpx.Response(
                status, headers={"Retry-After": "9"}, json={"error": KEY, "usageMetadata": {"promptTokenCount": 3}}
            ),
            httpx.Response(200, json={"embeddings": [{"values": [1]}]}),
        ]
    )
    client = GeminiEmbedder(KEY, dimensions=1, transport=httpx.MockTransport(lambda _: next(responses)))
    with capture_logs() as events:
        assert await client.embed(["doc"]) == [[1]]
    sleep.assert_awaited_once_with(9)
    assert [(e["success"], e["prompt_tokens"]) for e in events] == [(False, 3), (True, None)]
    assert KEY not in str(events)


async def test_persistent_overload_stops_after_bounded_exponential_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    client = GeminiEmbedder(KEY, transport=httpx.MockTransport(lambda _: httpx.Response(503, text=KEY)))
    with pytest.raises(RetryableModelFailure, match="^embedding_http_503$"):
        await client.embed(["doc"])
    assert [call.args for call in sleep.await_args_list] == [(2,), (4,), (8,)]


@pytest.mark.parametrize("status", [400, 401, 403, 408, 409, 425])
async def test_a_terminal_refusal_is_metered_once_without_exposing_the_key(status: int) -> None:
    client = GeminiEmbedder(KEY, transport=httpx.MockTransport(lambda _: httpx.Response(status, text=KEY)))
    with capture_logs() as events, pytest.raises(ModelError, match=f"^embedding_http_{status}$"):
        await client.embed(["doc"])
    assert len(events) == 1 and KEY not in str(events)


def test_host_and_worker_select_the_configured_model_and_width() -> None:
    default = embedder_from_environment(GEMINI)
    assert isinstance(default, Embedder) and (default.model, default.dimensions) == ("gemini-embedding-2", 1024)
    env = dict(GEMINI, CME_EMBEDDING_MODEL="new-model", CME_EMBEDDING_DIMENSIONS="768")
    host = embedder_from_environment(env)
    worker = worker_settings(
        dict(
            env,
            CME_RUNTIME_ROLE="rt",
            CME_WORKER_USERS="a",
            CME_LLM_BASE_URL="http://offline",
            CME_LLM_API_KEY="fixture",
            CME_EXTRACTOR_MODEL="extract",
        )
    ).embedder
    assert host == worker and isinstance(host, GeminiEmbedder)
    assert (host.model, host.dimensions) == ("new-model", 768)


@pytest.mark.parametrize(
    "override,code",
    [
        ({"CME_GEMINI_API_KEY": " "}, "cme_gemini_api_key_required"),
        ({"CME_GEMINI_API_KEY": KEY + "\nprivate"}, "cme_gemini_api_key_invalid"),
        ({"CME_EMBEDDING_PROVIDER": KEY}, "cme_embedding_provider_invalid"),
        ({"CME_EMBEDDING_MODEL": "../" + KEY}, "cme_embedding_model_invalid"),
        ({"CME_EMBEDDING_DIMENSIONS": KEY}, "cme_embedding_dimensions_invalid"),
    ],
)
def test_invalid_settings_fail_at_startup_with_a_static_code(override: dict[str, str], code: str) -> None:
    with pytest.raises(ValueError, match=f"^{code}$"):
        embedder_from_environment(GEMINI | override)


def test_a_width_without_a_pgvector_slot_refuses_to_start() -> None:
    with pytest.raises(EntryError) as error:
        embedder_from_environment(dict(GEMINI, CME_EMBEDDING_DIMENSIONS="777"))
    assert error.value.detail == "embedding_dimensions_unsupported"


def test_unset_provider_keeps_the_onnx_asset_and_lexical_defaults(tmp_path: Path) -> None:
    for filename in ("model.onnx", "tokenizer.json"):
        (tmp_path / filename).touch()
    asset = {"CME_EMBEDDING_ASSET": "bge-m3", "CME_EMBEDDING_DIR": str(tmp_path)}
    for env in ({}, {"CME_EMBEDDING_PROVIDER": "onnx"}):
        assert embedder_from_environment(env) is None
        model = embedder_from_environment(env | asset)
        assert isinstance(model, OnnxEmbedder) and model.model == "BAAI/bge-m3" and model.dimensions == 1024

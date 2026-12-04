"""Offline controls for the external G5 provider transport."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from evaluation.pilot import w5_external_provider as external
from evaluation.pilot.w5_external_provider import (
    ExternalMeteredModel,
    ExternalModelPlan,
    ExternalProviderBudget,
    reconcile_ledger,
)

URL = "https://provider.invalid/v1/chat/completions"
EMB = "https://provider.invalid/v1beta/models/embed:batchEmbedContents"


def plan(**overrides: object) -> ExternalModelPlan:
    base: dict[str, object] = dict(
        completion_url=URL,
        embedding_url=EMB,
        completion_model="model-one",
        embedding_model="embedding-one",
        chat_style="openai-chat-json-object-v1",
        embedding_style="gemini-batch-embed-contents-v1",
        embedding_dimensions=64,
        temperature=0,
        seed=7,
        max_output_tokens=256,
        max_input_tokens_per_attempt=1024,
        max_attempts_per_call=3,
        min_interval_seconds=Decimal("0.01"),
        proposal_prompt="propose",
        freeform_prompt="freeform",
        score_prompt="score",
        input_usd_per_million=Decimal("0.10"),
        output_usd_per_million=Decimal("0.20"),
        embedding_usd_per_million=Decimal("0.05"),
        budget=ExternalProviderBudget(calls=16, input_tokens=32_768, output_tokens=4_096, cost_usd=Decimal("1")),
    )
    base.update(overrides)
    return ExternalModelPlan.model_validate(base)


def chat_body(content: str = '{"predicate":null}', *, prompt: int = 12, completion: int = 4) -> dict:
    return {
        "model": "model-one",
        "choices": [{"finish_reason": "stop", "message": {"content": content}}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
    }


def v64(*head: float) -> list[float]:
    """A unit vector whose leading components are the given ones."""
    tail = [0.0] * (64 - len(head))
    return [*head, *tail]


def embed_body(*vectors: list[float], prompt: int = 9) -> dict:
    return {
        "embeddings": [{"values": vector} for vector in vectors],
        "usageMetadata": {"promptTokenCount": prompt},
    }


class Recorder:
    def __init__(self, responses: list[httpx.Response]) -> None:
        self.responses = responses
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.responses.pop(0)


def model(tmp_path: Path, recorder: Recorder, **overrides: object) -> ExternalMeteredModel:
    external._PACERS.clear()
    client = httpx.AsyncClient(transport=httpx.MockTransport(recorder), trust_env=False)
    sleeps: list[float] = []

    async def sleeper(delay: float) -> None:
        sleeps.append(delay)

    instance = ExternalMeteredModel(plan(**overrides), client, tmp_path / "ledger.jsonl", "secret-key")
    _OPEN.append(instance)
    instance.sleeper = sleeper
    instance.sleeps = sleeps  # type: ignore[attr-defined]
    return instance


_OPEN: list[ExternalMeteredModel] = []


@pytest.fixture(autouse=True)
def _isolated_pacers():
    external._PACERS.clear()
    yield
    external._PACERS.clear()
    while _OPEN:
        _OPEN.pop().log.close()


def test_credential_is_required(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="provider_credential_required"):
        ExternalMeteredModel(plan(), httpx.AsyncClient(), tmp_path / "x.jsonl", "")


def test_chat_settles_exact_reported_usage(tmp_path: Path) -> None:
    import asyncio

    recorder = Recorder([httpx.Response(200, json=chat_body(), headers={"x-request-id": "req-1"})])
    instance = model(tmp_path, recorder)
    answer = asyncio.run(instance.ask("propose", "propose", {"passages": ["a", "b"]}))
    assert answer == '{"predicate":null}'
    assert instance.calls == 1 and instance.inputs == 12 and instance.outputs == 4
    # 12 prompt at 0.10/M + 4 completion at 0.20/M
    assert instance.cost == (Decimal(12) * Decimal("0.10") + Decimal(4) * Decimal("0.20")) / 1_000_000
    assert instance.receipt_ids == {"req-1"}
    headers = recorder.requests[0].headers
    assert headers["authorization"] == "Bearer secret-key"
    assert "x-goog-api-key" not in headers
    rows = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert [row["status"] for row in rows] == ["reserved", "response", "settled"]
    assert rows[2]["input_tokens"] == 12


def test_embedding_returns_unit_vectors_and_rejects_width(tmp_path: Path) -> None:
    import asyncio

    (tmp_path / "a").mkdir()
    good = embed_body(v64(0.6, 0.8), v64(1.0))
    recorder = Recorder([httpx.Response(200, json=good)])
    instance = model(tmp_path / "a", recorder)
    vectors = asyncio.run(instance.embed(["first", "second"]))
    assert vectors[0] == v64(0.6, 0.8) and len(vectors) == 2
    request = recorder.requests[0]
    body = json.loads(request.content)
    assert [row["outputDimensionality"] for row in body["requests"]] == [64, 64]
    assert body["requests"][0]["content"]["parts"][0]["text"] == "first"
    assert body["requests"][1]["content"]["parts"][0]["text"] == "second"
    assert instance.inputs == 9 and instance.outputs == 0
    assert request.headers["x-goog-api-key"] == "secret-key"
    assert "authorization" not in request.headers

    short = embed_body([0.6, 0.8], v64(1.0))
    (tmp_path / "b").mkdir()
    broken = model(tmp_path / "b", Recorder([httpx.Response(200, json=short)] * 3))
    with pytest.raises(ValueError, match="invalid_embedding_width"):
        asyncio.run(broken.embed(["first", "second"]))


def test_embedding_rejects_unnormalized_vector(tmp_path: Path) -> None:
    import asyncio

    (tmp_path / "c").mkdir()
    instance = model(tmp_path / "c", Recorder([httpx.Response(200, json=embed_body(v64(0.1, 0.1)))]))
    with pytest.raises(ValueError, match="invalid_embedding_norm"):
        asyncio.run(instance.embed(["first"]))


def test_429_honors_retry_after_and_records_the_deadline(tmp_path: Path) -> None:
    import asyncio

    recorder = Recorder(
        [
            httpx.Response(429, headers={"retry-after": "4"}, json={"error": "slow down"}),
            httpx.Response(200, json=chat_body(), headers={"x-request-id": "req-2"}),
        ]
    )
    instance = model(tmp_path, recorder)
    asyncio.run(instance.ask("score", "score", {"p": 1}))
    assert instance.sleeps == [4.0]
    assert len(recorder.requests) == 2
    rows = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert [row["status"] for row in rows] == [
        "reserved",
        "response",
        "retry_scheduled",
        "reserved",
        "response",
        "settled",
    ]
    assert rows[2]["delay_seconds"] == 4.0
    assert rows[1]["attempt"] == 1 and rows[4]["attempt"] == 2


def test_model_echo_mismatch_is_refused_after_bounded_attempts(tmp_path: Path) -> None:
    import asyncio

    wrong = chat_body()
    wrong["model"] = "another-model"
    recorder = Recorder([httpx.Response(200, json=wrong)] * 3)
    instance = model(tmp_path, recorder)
    with pytest.raises(ValueError, match="provider_receipt_mismatch"):
        asyncio.run(instance.ask("propose", "propose", {}))
    assert len(recorder.requests) == 3


def test_truncated_output_is_not_accepted_as_an_answer(tmp_path: Path) -> None:
    import asyncio

    truncated = {
        "model": "model-one",
        "choices": [{"finish_reason": "length", "message": {"content": None}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 256, "total_tokens": 268},
    }
    recorder = Recorder([httpx.Response(200, json=truncated)])
    instance = model(tmp_path, recorder)
    with pytest.raises(ValueError, match="model_output_truncated"):
        asyncio.run(instance.ask("propose", "propose", {}))


def test_budget_is_refused_before_transmission(tmp_path: Path) -> None:
    import asyncio

    recorder = Recorder([httpx.Response(200, json=chat_body()) for _ in range(2)])
    instance = model(
        tmp_path,
        recorder,
        budget=ExternalProviderBudget(calls=2, input_tokens=4096, output_tokens=512, cost_usd=Decimal("1")),
    )
    asyncio.run(instance.ask("score", "score", {}))
    asyncio.run(instance.ask("score", "score", {}))
    with pytest.raises(ValueError, match="external_provider_budget_exceeded"):
        asyncio.run(instance.ask("score", "score", {}))
    assert len(recorder.requests) == 2


def test_duplicate_provider_receipt_is_refused(tmp_path: Path) -> None:
    import asyncio

    recorder = Recorder(
        [
            httpx.Response(200, json=chat_body(), headers={"x-request-id": "same"}),
            httpx.Response(200, json=chat_body(), headers={"x-request-id": "same"}),
            httpx.Response(200, json=chat_body(), headers={"x-request-id": "same"}),
            httpx.Response(200, json=chat_body(), headers={"x-request-id": "same"}),
        ]
    )
    instance = model(tmp_path, recorder)
    asyncio.run(instance.ask("score", "score", {}))
    with pytest.raises(ValueError, match="provider_receipt_mismatch"):
        asyncio.run(instance.ask("score", "score", {}))


def test_invalid_json_body_is_retried_then_refused(tmp_path: Path) -> None:
    import asyncio

    recorder = Recorder([httpx.Response(200, content=b"not json", headers={"x-request-id": "a"})] * 3)
    instance = model(tmp_path, recorder)
    with pytest.raises(ValueError, match="provider_invalid_json"):
        asyncio.run(instance.ask("score", "score", {}))


def test_reconciliation_recomputes_from_settled_rows(tmp_path: Path) -> None:
    import asyncio

    recorder = Recorder(
        [
            httpx.Response(200, json=chat_body(prompt=10, completion=2), headers={"x-request-id": "r1"}),
            httpx.Response(200, json=embed_body(v64(1.0), prompt=5)),
        ]
    )
    instance = model(tmp_path, recorder)
    asyncio.run(instance.ask("score", "score", {}))
    asyncio.run(instance.embed(["text"]))
    summary = reconcile_ledger([tmp_path / "ledger.jsonl"])
    assert summary["physical_posts"] == 2
    assert summary["settled_posts"] == 2 and summary["unsettled_posts"] == 0
    assert summary["input_tokens"] == 15 and summary["output_tokens"] == 2
    expected = (
        Decimal(10) * Decimal("0.10") + Decimal(2) * Decimal("0.20") + Decimal(5) * Decimal("0.05")
    ) / 1_000_000
    assert Decimal(str(summary["settled_cost_usd"])) == expected
    assert summary["provider_request_ids"] == 1
    assert summary["operations"] == {"score": 1, "embed": 1}


def test_pacer_enforces_the_signed_minimum_spacing(tmp_path: Path) -> None:
    import asyncio

    recorder = Recorder([httpx.Response(200, json=chat_body()) for _ in range(3)])
    instance = model(tmp_path, recorder, min_interval_seconds=Decimal("0.2"))
    started = asyncio.run(_spaced(instance))
    assert started >= 0.35, "two additional posts must wait for the signed interval"


def test_schedule_budget_must_cover_the_worst_case() -> None:
    tight = plan(budget=ExternalProviderBudget(calls=4, input_tokens=4096, output_tokens=512, cost_usd=Decimal("1")))
    with pytest.raises(ValueError, match="insufficient_p_worst_case_provider_budget"):
        tight.require_schedule_budget(4, 3)
    roomy = plan()
    roomy.require_schedule_budget(4, 3)


def test_plan_requires_distinct_operations() -> None:
    with pytest.raises(ValueError, match="distinct_operation_urls_required"):
        plan(embedding_url=URL)


async def _spaced(instance: ExternalMeteredModel) -> float:
    import time

    started = time.monotonic()
    for _ in range(3):
        await instance.ask("score", "score", {})
    return time.monotonic() - started

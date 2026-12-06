"""Offline controls for the external G5 provider transport."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from chronamind_cognition.candidates import Predicate
from evaluation.pilot import w5_external_provider as external
from evaluation.pilot.w5_external_provider import (
    ExternalMeteredModel,
    ExternalModelPlan,
    ExternalProviderBudget,
    reconcile_ledger,
)

URL = "https://provider.invalid/v1/chat/completions"
EMB = "https://provider.invalid/v1beta/models/embedding-one:batchEmbedContents"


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


def model(
    tmp_path: Path,
    recorder: Recorder,
    *,
    credentials: tuple[str, ...] | None = None,
    embedding: str | tuple[str, ...] = "embed-key",
    reset_clocks: bool = True,
    **overrides: object,
) -> ExternalMeteredModel:
    if reset_clocks:
        external._PACERS.clear()
        external._CURSORS.clear()
    client = httpx.AsyncClient(transport=httpx.MockTransport(recorder), trust_env=False)
    sleeps: list[float] = []

    async def sleeper(delay: float) -> None:
        sleeps.append(delay)

    instance = ExternalMeteredModel(
        plan(**overrides),
        client,
        tmp_path / "ledger.jsonl",
        credentials if credentials is not None else "chat-key",
        embedding_credential=embedding,
    )
    _OPEN.append(instance)
    instance.sleeper = sleeper
    _SLEEPS[id(instance)] = sleeps
    return instance


_OPEN: list[ExternalMeteredModel] = []
_SLEEPS: dict[int, list[float]] = {}


def sleeps_for(instance: ExternalMeteredModel) -> list[float]:
    """The delays the transport asked for, captured without adding test state to the transport."""
    return _SLEEPS[id(instance)]


@pytest.fixture(autouse=True)
def _isolated_pacers():
    external._PACERS.clear()
    external._CURSORS.clear()
    yield
    external._PACERS.clear()
    external._CURSORS.clear()
    while _OPEN:
        _OPEN.pop().log.close()


def test_credential_is_required(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="provider_credential_required"):
        ExternalMeteredModel(plan(), httpx.AsyncClient(), tmp_path / "x.jsonl", "", embedding_credential="e")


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
    settled = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()][-1]
    assert settled["provider_receipt_sha256"] == external.sha256(b"req-1").hexdigest()[:32]
    headers = recorder.requests[0].headers
    assert headers["authorization"] == "Bearer chat-key"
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
    assert request.headers["x-goog-api-key"] == "embed-key"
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
    assert sleeps_for(instance) == [4.0]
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
    recorder = Recorder([httpx.Response(200, json=truncated, headers={"x-request-id": "r1"})])
    instance = model(tmp_path, recorder)
    with pytest.raises(ValueError, match="model_output_truncated"):
        asyncio.run(instance.ask("propose", "propose", {}))


def test_budget_is_refused_before_transmission(tmp_path: Path) -> None:
    import asyncio

    recorder = Recorder([httpx.Response(200, json=chat_body(), headers={"x-request-id": f"r{i}"}) for i in range(2)])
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

    recorder = Recorder([httpx.Response(200, json=chat_body(), headers={"x-request-id": f"s{i}"}) for i in range(3)])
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


def test_credentials_must_be_two_distinct_secrets(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="provider_credential_required"):
        ExternalMeteredModel(plan(), httpx.AsyncClient(), tmp_path / "a.jsonl", "only-one")
    with pytest.raises(ValueError, match="distinct_provider_credentials_required"):
        ExternalMeteredModel(plan(), httpx.AsyncClient(), tmp_path / "b.jsonl", "same", embedding_credential="same")


def test_endpoints_must_be_canonical_https_and_name_the_model() -> None:
    with pytest.raises(ValueError, match="https_endpoint_required"):
        plan(completion_url="http://provider.invalid/v1/chat/completions")
    with pytest.raises(ValueError, match="canonical_endpoint_required"):
        plan(completion_url="https://provider.invalid/v1/chat/completions?key=leak")
    with pytest.raises(ValueError, match="embedding_url_model_mismatch"):
        plan(embedding_url="https://provider.invalid/v1beta/models/other:batchEmbedContents")


def test_provider_substitution_metadata_is_refused(tmp_path: Path) -> None:
    import asyncio

    recorder = Recorder(
        [
            httpx.Response(
                200,
                json=chat_body(),
                headers={"x-request-id": "r1", "x-coarena-substituted-from": "other-model"},
            )
        ]
    )
    instance = model(tmp_path, recorder)
    with pytest.raises(ValueError, match="model_substituted_by_provider"):
        asyncio.run(instance.ask("score", "score", {}))


def test_chat_answer_without_a_receipt_is_refused(tmp_path: Path) -> None:
    import asyncio

    recorder = Recorder([httpx.Response(200, json=chat_body()) for _ in range(3)])
    instance = model(tmp_path, recorder)
    with pytest.raises(ValueError, match="provider_receipt_mismatch"):
        asyncio.run(instance.ask("score", "score", {}))


def test_each_physical_attempt_is_charged_to_the_budget(tmp_path: Path) -> None:
    import asyncio

    recorder = Recorder(
        [
            httpx.Response(429, headers={"retry-after": "1"}, json={"error": "slow"}),
            httpx.Response(200, json=chat_body(), headers={"x-request-id": "r1"}),
        ]
    )
    instance = model(
        tmp_path,
        recorder,
        budget=ExternalProviderBudget(calls=1, input_tokens=4096, output_tokens=512, cost_usd=Decimal("1")),
    )
    with pytest.raises(ValueError, match="external_provider_budget_exceeded"):
        asyncio.run(instance.ask("score", "score", {}))
    assert len(recorder.requests) == 1
    rows = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert sum(1 for row in rows if row["status"] == "reserved") == 1


def test_retry_after_rejects_hostile_values() -> None:
    request = httpx.Request("POST", URL)
    nan = httpx.Response(429, headers={"retry-after": "nan"}, request=request)
    assert external._retry_after(nan, b"{}") == external._MAX_RETRY_AFTER_SECONDS
    negative = httpx.Response(429, headers={"retry-after": "-30"}, request=request)
    assert external._retry_after(negative, b"{}") == external._MAX_RETRY_AFTER_SECONDS
    future = httpx.Response(429, headers={"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}, request=request)
    assert external._retry_after(future, b"{}") == 0.0


def test_reconciliation_separates_engine_evidence_and_refuses_broken_journals(tmp_path: Path) -> None:
    import asyncio

    recorder = Recorder([httpx.Response(200, json=chat_body(), headers={"x-request-id": "r1"})])
    instance = model(tmp_path, recorder)
    asyncio.run(instance.ask("score", "score", {}))
    with (tmp_path / "ledger.jsonl").open("a") as handle:
        handle.write(json.dumps({"operation": "freeform_admit", "slot": 1}) + "\n")
    summary = reconcile_ledger([tmp_path / "ledger.jsonl"])
    assert summary["engine_evidence_rows"] == 1 and summary["physical_posts"] == 1

    orphan = tmp_path / "orphan.jsonl"
    orphan.write_text(
        json.dumps(
            dict(
                attempt=1,
                operation="score",
                status="settled",
                input_tokens=1,
                output_tokens=1,
                cost_usd="0",
                provider_receipt_sha256="x",
            )
        )
        + "\n"
    )
    with pytest.raises(ValueError, match="settlement_without_reservation_in_ledger"):
        reconcile_ledger([orphan])


def test_oversized_prompt_is_refused_before_transmission(tmp_path: Path) -> None:
    import asyncio

    recorder = Recorder([])
    instance = model(tmp_path, recorder, max_input_tokens_per_attempt=256)
    with pytest.raises(ValueError, match="provider_request_exceeds_input_cap"):
        asyncio.run(instance.ask("score", "score", {"passage": "x" * 400}))
    assert not recorder.requests


# ---------------------------------------------------------------- credential rotation
def _answers(count: int) -> Recorder:
    return Recorder([httpx.Response(200, json=chat_body(), headers={"x-request-id": f"k{i}"}) for i in range(count)])


def _bearers(recorder: Recorder) -> list[str]:
    return [request.headers["authorization"] for request in recorder.requests]


def test_chat_credentials_rotate_one_for_one(tmp_path: Path) -> None:
    import asyncio

    keys = ("key-a", "key-b", "key-c")
    recorder = _answers(6)
    instance = model(tmp_path, recorder, credentials=keys, chat_credential_count=3)
    for _ in range(6):
        asyncio.run(instance.ask("score", "score", {}))
    assert _bearers(recorder) == ["Bearer " + key for key in keys * 2]
    rows = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert [row["credential_index"] for row in rows if row["status"] == "reserved"] == [0, 1, 2, 0, 1, 2]
    assert reconcile_ledger([tmp_path / "ledger.jsonl"])["credentials_used"] == 3


def test_rotation_is_shared_across_clients_of_one_endpoint(tmp_path: Path) -> None:
    import asyncio

    # The two arms of one scenario open separate clients. A per-client cursor would start both at
    # key zero and halve the throughput the plan was sized for, so the cursor is per endpoint.
    first_recorder = _answers(1)
    first = model(tmp_path, first_recorder, credentials=("key-a", "key-b"), chat_credential_count=2)
    asyncio.run(first.ask("score", "score", {}))
    (tmp_path / "second").mkdir()
    second_recorder = _answers(1)
    second = model(
        tmp_path / "second",
        second_recorder,
        credentials=("key-a", "key-b"),
        chat_credential_count=2,
        reset_clocks=False,
    )
    asyncio.run(second.ask("score", "score", {}))
    assert _bearers(first_recorder) == ["Bearer key-a"]
    assert _bearers(second_recorder) == ["Bearer key-b"]


def test_repeated_chat_credential_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="distinct_provider_credentials_required"):
        model(tmp_path, _answers(1), credentials=("same", "same"), chat_credential_count=2)


def test_embedding_credential_cannot_also_be_a_chat_credential(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="distinct_provider_credentials_required"):
        ExternalMeteredModel(
            plan(chat_credential_count=2),
            httpx.AsyncClient(),
            tmp_path / "ledger.jsonl",
            ("key-a", "embed-key"),
            embedding_credential="embed-key",
        )


def test_credential_count_must_match_the_signed_plan(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="chat_credential_count_mismatch"):
        model(tmp_path, _answers(1), credentials=("key-a", "key-b"), chat_credential_count=1)
    with pytest.raises(ValueError, match="chat_credential_count_mismatch"):
        model(tmp_path, _answers(1), credentials=("key-a",), chat_credential_count=3)


def test_ten_credentials_rotate_and_each_keeps_its_own_clock(tmp_path: Path) -> None:
    import asyncio
    import time

    # Ten keys is the measured shape of the current provider: independent buckets, about two concurrent
    # requests each. The plan has to admit the count or the launch cannot use the capacity it has.
    keys = tuple(f"key-{index:02d}" for index in range(10))
    recorder = _answers(20)
    instance = model(
        tmp_path,
        recorder,
        credentials=keys,
        chat_credential_count=10,
        min_interval_seconds=Decimal("0.05"),
        budget=ExternalProviderBudget(calls=40, input_tokens=65_536, output_tokens=4_096, cost_usd=Decimal("1")),
    )

    async def burst() -> float:
        started = time.monotonic()
        for _ in range(20):
            await instance.ask("score", "score", {})
        return time.monotonic() - started

    elapsed = asyncio.run(burst())
    assert _bearers(recorder) == ["Bearer " + key for key in keys * 2]
    assert elapsed < 1.5, "ten buckets must not be serialised behind one clock"
    totals = reconcile_ledger([tmp_path / "ledger.jsonl"])
    assert totals["chat_credentials_used"] == 10


def test_a_rate_limited_key_hands_the_retry_to_another_key(tmp_path: Path) -> None:
    import asyncio

    recorder = Recorder(
        [
            httpx.Response(429, headers={"retry-after": "0"}, json={"error": "slow down"}),
            httpx.Response(200, json=chat_body(), headers={"x-request-id": "after-rotation"}),
        ]
    )
    instance = model(tmp_path, recorder, credentials=("key-a", "key-b"), chat_credential_count=2)
    asyncio.run(instance.ask("score", "score", {}))
    assert _bearers(recorder) == ["Bearer key-a", "Bearer key-b"]
    rows = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert [row["credential_index"] for row in rows if row["status"] == "response"] == [0, 1]


def _embed_answers(count: int) -> Recorder:
    return Recorder(
        [
            httpx.Response(200, json=embed_body(v64(1.0)), headers={"x-request-id": f"e{index}"})
            for index in range(count)
        ]
    )


def _embed_keys(recorder: Recorder) -> list[str]:
    return [request.headers["x-goog-api-key"] for request in recorder.requests]


def test_embedding_credentials_rotate_one_for_one(tmp_path: Path) -> None:
    import asyncio

    keys = ("emb-a", "emb-b", "emb-c")
    recorder = _embed_answers(6)
    instance = model(tmp_path, recorder, embedding=keys, embedding_credential_count=3)
    for _ in range(6):
        asyncio.run(instance.embed(["passage"]))
    assert _embed_keys(recorder) == list(keys * 2)
    rows = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert [row["credential_index"] for row in rows if row["status"] == "reserved"] == [0, 1, 2, 0, 1, 2]
    totals = reconcile_ledger([tmp_path / "ledger.jsonl"])
    assert totals["embedding_credentials_used"] == 3
    # A union count would read one key here only if the two providers were conflated; they are not.
    assert totals["chat_credentials_used"] == 0


def test_repeated_embedding_credential_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="distinct_provider_credentials_required"):
        model(tmp_path, _embed_answers(1), embedding=("same", "same"), embedding_credential_count=2)


def test_embedding_credential_count_must_match_the_signed_plan(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="embedding_credential_count_mismatch"):
        model(tmp_path, _embed_answers(1), embedding=("emb-a", "emb-b"), embedding_credential_count=1)
    with pytest.raises(ValueError, match="embedding_credential_count_mismatch"):
        model(tmp_path, _embed_answers(1), embedding=("emb-a",), embedding_credential_count=3)


def test_a_rate_limited_embedding_key_hands_the_retry_to_another_key(tmp_path: Path) -> None:
    import asyncio

    # The quota that stopped the previous edition was per key, so a retry that stayed on the
    # refused key would spend the ladder inside one exhausted bucket.
    recorder = Recorder(
        [
            httpx.Response(429, headers={"retry-after": "0"}, json={"error": "quota"}),
            httpx.Response(200, json=embed_body(v64(1.0)), headers={"x-request-id": "second"}),
        ]
    )
    instance = model(tmp_path, recorder, embedding=("emb-a", "emb-b"), embedding_credential_count=2)
    asyncio.run(instance.embed(["passage"]))
    assert _embed_keys(recorder) == ["emb-a", "emb-b"]


def test_each_embedding_credential_keeps_its_own_spacing_clock(tmp_path: Path) -> None:
    import asyncio
    import time

    instance = model(
        tmp_path,
        _embed_answers(6),
        embedding=("emb-a", "emb-b", "emb-c"),
        embedding_credential_count=3,
        min_interval_seconds=Decimal("0.2"),
    )

    async def burst() -> float:
        started = time.monotonic()
        for _ in range(6):
            await instance.embed(["passage"])
        return time.monotonic() - started

    elapsed = asyncio.run(burst())
    assert elapsed < 1.0, "embedding rotation did not open independent spacing clocks"
    assert elapsed >= 0.18, "each embedding credential must still wait for its own interval"


def test_each_credential_keeps_its_own_spacing_clock(tmp_path: Path) -> None:
    import asyncio
    import time

    recorder = _answers(6)
    instance = model(
        tmp_path,
        recorder,
        credentials=("key-a", "key-b", "key-c"),
        chat_credential_count=3,
        min_interval_seconds=Decimal("0.2"),
    )

    async def burst() -> float:
        started = time.monotonic()
        for _ in range(6):
            await instance.ask("score", "score", {})
        return time.monotonic() - started

    elapsed = asyncio.run(burst())
    # Six posts over three clocks of 0.2 s: the second post of each key waits, so the run must cost
    # about one interval, not five. A single shared clock would take at least 1.0 s here.
    assert elapsed < 1.0, "rotation did not open independent spacing clocks"
    assert elapsed >= 0.18, "each credential must still wait for its own signed interval"


def test_a_short_retry_after_cannot_shorten_the_backoff(tmp_path: Path) -> None:
    import asyncio

    # A per-minute bucket answers "4" while it is still empty. A ladder that shrank to that value
    # would spend every attempt inside one window and fail a call one more window would settle.
    recorder = Recorder(
        [
            httpx.Response(429, headers={"retry-after": "0"}, json={"error": "slow down"}),
            httpx.Response(429, headers={"retry-after": "0"}, json={"error": "slow down"}),
            httpx.Response(200, json=chat_body(), headers={"x-request-id": "settled-later"}),
        ]
    )
    instance = model(tmp_path, recorder, min_interval_seconds=Decimal("0.05"), max_attempts_per_call=3)
    asyncio.run(instance.ask("score", "score", {}))
    # The backoff floor wins over the provider's shorter advice both times, so the ladder still grows.
    assert sleeps_for(instance) == [0.05, 0.1]
    rows = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert [row["status"] for row in rows if row["status"] == "retry_scheduled"] == [
        "retry_scheduled",
        "retry_scheduled",
    ]


def test_a_truncated_answer_costs_a_schema_attempt_instead_of_the_cell(tmp_path: Path) -> None:
    import asyncio

    truncated = {
        "model": "model-one",
        "choices": [{"finish_reason": "length", "message": {"content": None}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 256, "total_tokens": 268},
    }
    recorder = Recorder(
        [
            httpx.Response(200, json=truncated, headers={"x-request-id": "short-1"}),
            httpx.Response(200, json=chat_body(), headers={"x-request-id": "short-2"}),
        ]
    )
    instance = model(tmp_path, recorder)
    assert asyncio.run(instance.propose(("a",))) is None
    rows = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    violations = [row for row in rows if row.get("status") == "invalid_output"]
    assert violations and violations[0]["error"] == "document_violation"
    assert violations[0]["code"] == "model_output_truncated"
    assert "content_sha256" not in violations[0]


def test_a_choice_less_answer_costs_a_schema_attempt_instead_of_the_cell(tmp_path: Path) -> None:
    import asyncio

    empty = {
        "model": "model-one",
        "choices": [],
        "usage": {"prompt_tokens": 12, "completion_tokens": 0, "total_tokens": 12},
    }
    recorder = Recorder(
        [
            httpx.Response(200, json=empty, headers={"x-request-id": "empty-1"}),
            httpx.Response(200, json=chat_body(), headers={"x-request-id": "empty-2"}),
        ]
    )
    instance = model(tmp_path, recorder)
    assert asyncio.run(instance.predict(("a",))) is None
    rows = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert [row["code"] for row in rows if row.get("status") == "invalid_output"] == ["incomplete_p_provider_response"]


def test_four_unusable_documents_still_fail_the_call(tmp_path: Path) -> None:
    import asyncio

    truncated = {
        "model": "model-one",
        "choices": [{"finish_reason": "length", "message": {"content": None}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 256, "total_tokens": 268},
    }
    recorder = Recorder([httpx.Response(200, json=truncated, headers={"x-request-id": f"d{i}"}) for i in range(4)])
    instance = model(tmp_path, recorder, max_attempts_per_call=4)
    predicate = Predicate(context="the anchor locks", outcome="the beacon holds")
    with pytest.raises(ValueError, match="model_output_invalid"):
        asyncio.run(instance.score(predicate, "passage"))
    assert len(recorder.requests) == 4


def test_an_ungrounded_quote_costs_an_attempt_not_the_scenario(tmp_path: Path) -> None:
    import asyncio

    from chronamind_cognition.candidates import Predicate

    predicate = Predicate(context="the coil charges", outcome="the line settles")
    recorder = Recorder(
        [
            httpx.Response(
                200,
                json=chat_body('{"state":"support","quote":"a span that is not there"}'),
                headers={"x-request-id": "u1"},
            ),
            httpx.Response(
                200, json=chat_body('{"state":"support","quote":"the coil charges"}'), headers={"x-request-id": "u2"}
            ),
        ]
    )
    instance = model(tmp_path, recorder)
    answer = asyncio.run(instance.score(predicate, "when the coil charges the line settles"))
    assert answer.quote == "the coil charges"
    rows = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    codes = [row.get("code") for row in rows if row.get("status") == "invalid_output"]
    assert codes == ["ungrounded_quote"], "the malformed answer must be recorded, not silently retried"


def test_an_outside_context_answer_needs_no_span(tmp_path: Path) -> None:
    import asyncio

    from chronamind_cognition.candidates import Predicate

    # The rubric's fourth state asserts the passage is not about the predicate at all.
    recorder = Recorder(
        [httpx.Response(200, json=chat_body('{"state":"outside_context","quote":""}'), headers={"x-request-id": "o1"})]
    )
    instance = model(tmp_path, recorder)
    answer = asyncio.run(instance.score(Predicate(context="a", outcome="b"), "an unrelated passage"))
    assert answer.state == "outside_context"
    assert len(recorder.requests) == 1

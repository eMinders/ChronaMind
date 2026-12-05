"""Adverse, positive, refusal and real-worker controls using only an in-process HTTP transport."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from psycopg.pq import TransactionStatus

from custom_memory_engine.integrations.wire import ModelError
from evaluation.pilot.contextual_dev import history, manifest
from evaluation.pilot.contextual_score import action, cases, score, timing
from evaluation.pilot.contextual_wire import StudyClient
from evaluation.pilot.ergo_live import LUNA, persist


def event_files(directory: Path) -> list[Path]:
    return sorted(directory.glob("call-*.json"))


def preference(history: list[dict], turn: int, *, quote: str | None = None) -> dict:
    text = history[turn - 1]["text"]
    quote = quote or text
    start = text.index(quote)
    return dict(
        current=True,
        self=True,
        facet="preference",
        status="active",
        lifecycle="asserted",
        evidence=[dict(turn=turn, span=[start, start + len(quote)], content_equals_span=True)],
    )


def test_the_return_of_an_old_value_cannot_claim_recognition_of_the_reversal() -> None:
    roster = cases()["feedback"]["turns"]
    old = preference(roster, 1)
    assert action(roster, 3, [old])["action"] == "stale"
    result = action(roster, 5, [old])
    assert result["action"] == "correct" and result["confirmed"] == [1]
    assert action(roster, 5, [old, preference(roster, 5)])["state"] == "conflicting"
    assert action(roster, 5, [preference(roster, 5)])["confirmed"] == [5]


def test_mixed_exceptions_only_license_the_separately_supported_clause() -> None:
    roster = cases()["review"]["turns"]
    mixed = roster[2]
    supported = mixed["text"].split(". ")[0]
    assert action(roster, 3, [preference(roster, 3, quote=supported)])["action"] == "correct"
    for quote in (mixed["text"], mixed["limit_clause"]):
        decided = action(roster, 3, [preference(roster, 3, quote=quote)])
        assert decided["action"] == "wrong" and decided["false_promotion"]
    assert action(roster, 1, [])["action"] == "abstain"


def test_missing_observations_preserve_opportunities_and_nearest_rank_tail(tmp_path: Path) -> None:
    persist(tmp_path / "manifest.json", manifest("candidate"))
    report = score(tmp_path)["arms"]["baseline"]
    assert report["metrics"] == {
        "scheduled": 15,
        "nondefault_opportunities": 8,
        "default_opportunities": 8,
        "expected_personalization": 13,
        "episode_opportunities": 45,
    }
    assert report["actions_ordinary"] == {"correct": 0, "stale": 0, "wrong": 0, "abstain": 0, "missing": 15}
    assert list(report["recognition_delay_turns"].values()) == [None] * 5
    assert timing([10, 20, 30, 40]) == dict(n=4, median_ms=25.0, p95_ms=40)


async def test_identity_failure_cannot_be_retried_or_leak_the_response(tmp_path: Path) -> None:
    attempts = []

    def respond(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        return httpx.Response(
            200, json={"model": "unverified-secret", "choices": [{"message": {"content": "provider-secret"}}]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = StudyClient(tmp_path, "feedback", "baseline", "extraction", AsyncMock(), http)
        client.connection.info = SimpleNamespace(transaction_status=TransactionStatus.IDLE)  # type: ignore[assignment]
        with pytest.raises(ModelError, match="model_identity_unverified"):
            await client.complete_json([])
        with pytest.raises(RuntimeError, match="second_extraction_request"):
            await client.complete_json([])
    files = event_files(tmp_path)
    assert len(files) == 2 and len(attempts) == 1
    assert json.loads(files[1].read_bytes())["status"] == "repeated_extraction_refused"
    artifact = files[0].read_text()
    assert "unverified-secret" not in artifact and "provider-secret" not in artifact
    assert json.loads(artifact)["status"] == "model_identity_unverified"


async def test_exhausting_the_relation_allowance_leaves_the_extraction_budget_available(tmp_path: Path) -> None:
    for i in range(15):
        persist(
            tmp_path / f"call-{i:03}-baseline-captions-2.json",
            dict(phase="relation", arm="baseline", turn=2, stream="captions", physical=True, status="ok"),
        )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200, json={"model": LUNA, "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
            )
        )
    ) as http:
        conn = SimpleNamespace(info=SimpleNamespace(transaction_status=TransactionStatus.IDLE))
        rel = StudyClient(tmp_path, "feedback", "baseline", "relation", conn, http)  # type: ignore[arg-type]
        with pytest.raises(ModelError, match="budget_refused"):
            await rel.complete_json([])
        extract = StudyClient(tmp_path, "feedback", "candidate", "extraction", conn, http)  # type: ignore[arg-type]
        assert await extract.complete_json([]) == {}
        unexpected = StudyClient(tmp_path, "review", "candidate", "relation", conn, http)  # type: ignore[arg-type]
        with pytest.raises(ModelError, match="budget_refused"):
            await unexpected.complete_json([])
    persist(tmp_path / "manifest.json", manifest("candidate"))
    assert score(tmp_path)["arms"]["candidate"]["metrics"]["unexpected_separate_relation_questions"] == 1
    events = [json.loads(p.read_bytes()) for p in event_files(tmp_path)]
    assert sum(e["physical"] for e in events) == 16


@pytest.mark.integration
async def test_an_authentication_stop_preserves_every_remaining_episode_and_scheduled_opportunity(
    tmp_path: Path,
) -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, headers={"x-request-id": "private-receipt"})

    await history(tmp_path, "captions", "baseline", "local-only", transport=httpx.MockTransport(refused))
    persist(tmp_path / "manifest.json", manifest("candidate"))
    report = score(tmp_path)["arms"]["baseline"]
    assert report["usage"]["extraction_attempted"] == 1
    assert report["provider"]["extraction/provider_stop"] == 4
    assert report["actions_ordinary"]["abstain"] == 5
    assert report["day_seven"]["captions"]["exact_episodes"] == [1, 2, 3, 4, 5]
    receipt = json.loads(event_files(tmp_path)[0].read_bytes())
    assert receipt["receipt_id_source"] == "x-request-id" and len(receipt["receipt_id_sha256"]) == 64
    assert "private-receipt" not in repr(receipt)


@pytest.mark.integration
async def test_the_real_worker_retains_episodes_and_processes_the_turn_after_a_failed_extraction(
    tmp_path: Path,
) -> None:
    roster = cases()["feedback"]["turns"]

    def respond(request: httpx.Request) -> httpx.Response:
        message = json.loads(request.content)["messages"][-1]["content"]
        if roster[1]["text"] in message:
            return httpx.Response(503)
        if '"existing_memory"' in message:
            doc = {"relation": "update"}
        else:
            match = next(t for t in roster if t["text"] in message)
            doc = {
                "claims": [
                    dict(
                        quote=match["text"],
                        content=match["text"],
                        kind="claim",
                        semantic_slot="feedback_format",
                        cardinality="single",
                        preference_scope="current_default",
                        um_facet="preference",
                        assertion_mode="asserted",
                        entities=[],
                        subject_mention=None,
                        confidence=0.99,
                    )
                ]
                if "set" in match
                else []
            }
        return httpx.Response(
            200, json={"model": LUNA, "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(doc)}}]}
        )

    persist(tmp_path / "manifest.json", manifest("candidate"))
    with patch("evaluation.pilot.contextual_wire.asyncio.sleep", AsyncMock()):
        await history(tmp_path, "feedback", "baseline", "local-only", transport=httpx.MockTransport(respond))
    rows = json.loads((tmp_path / "feedback-baseline.json").read_bytes())
    assert [r["job"]["status"] for r in rows] == ["done", "queued", "done", "done", "done"]
    assert all(r["job"]["attempts"] == 1 for r in rows)
    assert rows[-1]["retention_snapshot"]["exact_episodes"] == [1, 2, 3, 4, 5]
    report = score(tmp_path)["arms"]["baseline"]
    assert report["usage"]["extraction_attempted"] == 5
    assert report["usage"]["relation_attempted"] >= 1
    assert report["provider"]["extraction/model_http_503"] == 1
    assert report["actions_ordinary"]["correct"] == 5
    assert report["recognition_delay_turns"]["feedback-5"] == 0

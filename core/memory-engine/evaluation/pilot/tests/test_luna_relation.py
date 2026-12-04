"""Offline controls for the bounded Luna relation wire and the frozen input roster."""

import json
from pathlib import Path

import httpx
import pytest

from custom_memory_engine.integrations.wire import ModelError
from evaluation.pilot.ergo_live import BAZAAR, URL, inputs
from evaluation.pilot.ergo_pg import ARMS, LUNA_MODEL, paired_rows, replay
from evaluation.pilot.luna_relation import LunaRelationClient
from evaluation.pilot.tests.test_ergo_pg import pinned_control, requires_database


def frozen_rows(model: str) -> list[dict]:
    rows = []
    for stream, turns in inputs().items():
        for turn, language, text in turns:
            for arm in ARMS:
                row: dict = dict(
                    stream=stream, turn=turn, language=language, text=text, arm=arm, model=model, reason="timeout"
                )
                # Two grounded synthetic candidates with identical content guarantee a trigram neighbour.
                if stream == "captions" and turn in (1, 4):
                    claim = dict(
                        content="Spanish",
                        quote="Spanish",
                        kind="claim",
                        semantic_slot=("language" if turn == 1 else "caption_language"),
                        cardinality="single",
                        assertion_mode="asserted",
                        um_facet="preference",
                        confidence=0.99,
                        preference_scope="current_default",
                    )
                    row.update(
                        reason="ok", http=200, returned_model=model, finish="stop", document={"claims": [claim]}
                    )
                rows.append(row)
    return rows


@pytest.mark.parametrize("model", [BAZAAR, LUNA_MODEL])
@pytest.mark.parametrize(
    ("field", "value"),
    [("returned_model", "alias"), ("finish", "length"), ("text", "unapproved"), ("language", "unknown")],
)
def test_only_verified_completions_on_frozen_inputs_are_admitted(model: str, field: str, value: str) -> None:
    rows = frozen_rows(model)
    assert len(paired_rows(rows, model)) == 32
    next(row for row in rows if row["reason"] == "ok")[field] = value
    with pytest.raises(ValueError):
        paired_rows(rows, model)


def body(relation: str = "duplicate") -> dict:
    return {
        "model": LUNA_MODEL,
        "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"relation": relation})}}],
    }


async def test_failed_relations_and_budget_exhaustion_never_retry_or_leak_messages() -> None:
    calls = 0

    def mock(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert str(request.url) == URL and request.method == "POST"
        assert json.loads(request.content)["max_tokens"] == 2048
        if calls == 1:
            return httpx.Response(307, headers={"Location": "https://example.invalid"})
        if calls == 2:
            return httpx.Response(200, json={**body(), "model": "alias"})
        if calls == 3:
            return httpx.Response(200, json={"model": LUNA_MODEL, "choices": [{"finish_reason": "length"}]})
        if calls == 4:
            raise httpx.ReadTimeout("sensitive")
        return httpx.Response(200, json=body("sensitive" if calls == 5 else "duplicate"))

    client = LunaRelationClient("synthetic", httpx.MockTransport(mock))
    try:
        for reason in ("http_error", "model_unverified", "truncated", "timeout", "invalid_relation"):
            with pytest.raises(ModelError, match=reason):
                await client.complete_json([])
        for _ in range(27):
            assert await client.complete_json([]) == {"relation": "duplicate"}
        with pytest.raises(ModelError, match="budget_exhausted"):
            await client.complete_json([])
        assert calls == client.attempted == 32
        assert [event["outcome"] for event in client.events] == ["failed"] * 5 + ["successful"] * 27 + [
            "budget_exhausted"
        ]
        assert "sensitive" not in json.dumps(client.events)
    finally:
        await client.aclose()


@pytest.mark.integration
@requires_database
@pinned_control
async def test_production_prepare_asks_only_real_lexical_questions(tmp_path: Path) -> None:
    calls = 0

    def mock(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        pair = json.loads(json.loads(request.content)["messages"][1]["content"])
        assert pair["new_statement"] == pair["existing_memory"] == "Spanish"
        return httpx.Response(200, json=body()) if calls == 1 else httpx.Response(503)

    client = LunaRelationClient("synthetic", httpx.MockTransport(mock))
    source, output = tmp_path / "rows.json", tmp_path / "state.json"
    source.write_text(json.dumps(frozen_rows(LUNA_MODEL)))
    try:
        await replay(source, output, model=LUNA_MODEL, client=client)
    finally:
        await client.aclose()
    result = json.loads(output.read_text())
    assert result["complete"] and len(result["snapshots"]) == 32
    assert result["relation_meter"] == dict(attempted=2, successful=1, failed=1, budget_exhausted=0)
    asked = [s for s in result["snapshots"] if s["relation_questions"]]
    assert [(s["stream"], s["turn"]) for s in asked] == [("captions", 4)] * 2
    assert [s["write_outcomes"][0]["reason_code"] for s in asked] == [
        "adjudicated_duplicate",
        "no_relation_established",
    ]
    assert all(len(s["relation_events"]) == s["relation_questions"] for s in result["snapshots"])
    assert all(s["embedding_calls"] == s["entity_calls"] == 0 for s in result["snapshots"])

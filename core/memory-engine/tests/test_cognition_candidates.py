"""Development-only observations invented here; run standalone with conftest disabled."""

import asyncio
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest

from chronamind_cognition.candidates import Generation, Method, generate_candidates
from chronamind_cognition.provider import SemanticProvider
from custom_memory_engine.api.entry import Call, CallerContext, Engine
from custom_memory_engine.api.read_handlers import Artifact, QueryResult
from custom_memory_engine.scope.access import Selector, resolve_read_set
from custom_memory_engine.scope.provenance import OpaqueReference, VisibleReference

_SCOPE = "/u/dev/"
_END = datetime(2020, 2, 20, tzinfo=UTC)
_START = _END - timedelta(days=20)
_EN = "On Atlas calls, I take notes on paper."
_AR = "في اجتماع Atlas أدوّن الملاحظات على الورق."
_PARAPHRASE = "At our check-in I reach for a notebook."
_COUNTER = "During our check-in I typed everything."
_MISSING = "The check-in took place."
_OUTSIDE = "I walked home."
_METHOD = Method("test-method", "1", "synthetic-parameters")
_PREDICATE = {"context": "during a check-in", "outcome": "uses paper for notes"}


def _row(i: str, text: str, kind: str = "claim", *, scope: str = _SCOPE, opaque: bool = False) -> Artifact:
    ref = (
        OpaqueReference("opaque-secret", "other")
        if opaque
        else VisibleReference("secret-source-" + i, scope, "turn", "evidence")
    )
    return Artifact(
        artifact_id=i,
        content=text,
        kind=kind,
        scope_path=scope,
        lifecycle="observed" if kind == "episode" else "asserted",
        verification="none",
        channel="procedures" if kind == "procedure" else "facts",
        provenance=(ref,),
    )


class _Wire:
    def __init__(self, failure: str | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.failure = failure

    async def complete_json(self, messages: Sequence[Mapping[str, str]], *, max_tokens: int) -> object:
        assert [m["role"] for m in messages] == ["system", "user"]
        data = json.loads(messages[1]["content"])
        self.calls.append(data)
        if "passages" in data:
            if self.failure == "no_relation":
                return {"predicate": None}
            if self.failure == "bad_proposal":
                return {"predicate": {**_PREDICATE, "latent": "unexpected"}}
            if set(data["passages"]) == {_EN, _AR, _PARAPHRASE}:
                return {"predicate": _PREDICATE}
            return {"predicate": None}
        passage = data["passage"]
        if passage == _COUNTER:
            if self.failure == "unavailable":
                raise TimeoutError()
            if self.failure == "ungrounded":
                return {"state": "support", "quote": _AR}
            if self.failure == "bad_score":
                return {"state": "probably", "quote": passage}
        state = {_MISSING: "undetermined", _OUTSIDE: "outside_context", _COUNTER: "counter"}.get(passage, "support")
        return {"state": state, "quote": passage}


class _Embedding:
    async def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        return [(1.0, 0.0) if text in {_EN, _AR, _PARAPHRASE, "take paper notes"} else (0.0, 1.0) for text in texts]


def _generate(wire: _Wire, *, reverse: bool = False, tier_c: bool = False, broken_vectors: bool = False) -> Generation:
    rows = [
        _row(str(i), t, "episode" if i == 1 else "claim")
        for i, t in enumerate((_EN, _AR, _PARAPHRASE, _COUNTER, _MISSING, _OUTSIDE))
    ]
    rows.extend(
        [
            _row("latent-id", "SEALED_METADATA", opaque=True),
            _row("foreign", "FOREIGN_TEXT", scope="/u/other/"),
            _row("old", "OLD_GUESS", "abstraction"),
        ]
    )
    if reverse:
        rows.reverse()
    windows = []

    async def query(call: Call) -> QueryResult:
        request = cast(dict, call.arguments["request"])
        assert request["mode"] == "historical_window" and request["scope"] == _SCOPE
        assert request["window_end"] == _END and call.ctx.tier == "B"
        windows.append(request["window_start"])
        facts = rows if request["window_start"] == _START else [r for r in rows if r.artifact_id in {"0", "3"}]
        return QueryResult(facts=facts, procedures=[_row("procedure", "take paper notes", "procedure")])

    engine = Engine(resolver=Mock(), methods=Mock(), handlers={"query": query})
    ctx = CallerContext(
        "dev", "C" if tier_c else "B", False, _SCOPE, resolve_read_set("dev", [Selector.of(_SCOPE)], ())
    )
    embedding = _Embedding()
    if broken_vectors:
        embedding.embed = AsyncMock(return_value=[[float("nan")]])
    result = asyncio.run(
        generate_candidates(
            engine,
            ctx,
            window_start=_START,
            window_end=_END,
            method=_METHOD,
            provider=SemanticProvider(wire),
            embedder=embedding,
            entity_names=["Atlas"],
        )
    )
    assert windows == [_START, _END - timedelta(days=7)]
    return result


def test_proposals_preserve_multilingual_evidence_and_distinguish_each_recall_arm() -> None:
    wire = _Wire()
    result = _generate(wire)
    assert not result.abstained
    (candidate,) = result.candidates
    assert candidate.predicate.model_dump() == _PREDICATE
    assert candidate.method == _METHOD and candidate.scope == _SCOPE
    assert (candidate.window_start, candidate.window_end) == (_START, _END)
    assert candidate.counts == (3, 1, 1)
    assert [(e.artifact_id, e.score.quote) for e in candidate.evidence[:3]] == list(
        zip(("0", "1", "2"), (_EN, _AR, _PARAPHRASE), strict=True)
    )
    assert all(e.source_ids == ("secret-source-" + e.artifact_id,) for e in candidate.evidence)
    groups = {(g.arm, g.artifact_ids) for g in result.recall}
    assert groups == {
        ("semantic", ("0", "1", "2")),
        ("semantic", ("3", "4", "5")),
        ("entity_cooccurrence", ("0", "1")),
        ("temporal_window", ("0", "3")),
        ("scope_conditioned", tuple("012345")),
        ("procedure_similarity", ("0", "1", "2")),
    }
    assert candidate.proposal_sources == tuple("012")
    assert _generate(_Wire(), reverse=True) == result


def test_each_blind_call_contains_only_the_proposed_relation_and_one_readable_passage() -> None:
    wire = _Wire()
    _generate(wire)
    scored = [c for c in wire.calls if "passage" in c]
    assert scored == [{**_PREDICATE, "passage": t} for t in (_EN, _AR, _PARAPHRASE, _COUNTER, _MISSING, _OUTSIDE)]
    assert all(set(c) == {"passages"} for c in wire.calls if "passage" not in c)
    serialized = json.dumps(wire.calls)
    assert not any(
        marker in serialized for marker in ("SEALED_METADATA", "FOREIGN_TEXT", "OLD_GUESS", "secret-source", _SCOPE)
    )


@pytest.mark.parametrize("failure", ["bad_proposal", "unavailable", "ungrounded", "bad_score"])
def test_a_provider_failure_discards_the_entire_attempt(failure: str) -> None:
    result = _generate(_Wire(failure))
    assert result.abstained and not result.candidates
    # An abstention that cannot name its cause cannot be classified when a study loses a scenario.
    assert result.reason and ":" in result.reason


def test_an_ungrounded_quote_names_itself() -> None:
    assert _generate(_Wire("ungrounded")).reason == "ValueError:ungrounded_score"


def test_no_proposed_relation_makes_no_blind_calls() -> None:
    wire = _Wire("no_relation")
    result = _generate(wire)
    assert not result.candidates and not result.abstained
    assert wire.calls and all("passages" in c for c in wire.calls)


def test_a_malformed_embedding_abstains_before_proposal() -> None:
    wire = _Wire()
    assert _generate(wire, broken_vectors=True).abstained
    assert not wire.calls


def test_a_tier_c_context_is_refused_before_the_provider_sees_anything() -> None:
    wire = _Wire()
    with pytest.raises(PermissionError):
        _generate(wire, tier_c=True)
    assert not wire.calls


def test_outside_context_needs_no_quote_and_still_keeps_its_evidence() -> None:
    """The rubric's own outside_context state has no span to quote, so rejecting it lost attempts."""

    class _NoQuote(_Wire):
        async def complete_json(self, messages, *, max_tokens):  # type: ignore[override]
            data = json.loads(messages[1]["content"])
            self.calls.append(data)
            if "passages" in data:
                return {"predicate": _PREDICATE}
            if data["passage"] == _OUTSIDE:
                return {"state": "outside_context", "quote": ""}
            return {"state": "support", "quote": data["passage"]}

    result = _generate(_NoQuote())
    assert not result.abstained, "a rubric-legal answer must not discard the generation"
    assert result.candidates, "the generation must still produce its candidate"
    states = {e.score.state for c in result.candidates for e in c.evidence}
    assert "outside_context" in states


def test_an_evidence_state_without_a_quote_is_still_refused() -> None:
    """Grounding is what protects a support claim from being fabricated; it must not loosen."""

    class _BareSupport(_Wire):
        async def complete_json(self, messages, *, max_tokens):  # type: ignore[override]
            data = json.loads(messages[1]["content"])
            self.calls.append(data)
            if "passages" in data:
                return {"predicate": _PREDICATE}
            if data["passage"] == _COUNTER:
                return {"state": "support", "quote": ""}
            return {"state": "support", "quote": data["passage"]}

    assert _generate(_BareSupport()).abstained


def test_a_quote_that_is_present_must_still_be_found_in_the_passage() -> None:
    class _WrongQuote(_Wire):
        async def complete_json(self, messages, *, max_tokens):  # type: ignore[override]
            data = json.loads(messages[1]["content"])
            self.calls.append(data)
            if "passages" in data:
                return {"predicate": _PREDICATE}
            if data["passage"] == _OUTSIDE:
                return {"state": "outside_context", "quote": "a span from somewhere else"}
            return {"state": "support", "quote": data["passage"]}

    assert _generate(_WrongQuote()).abstained

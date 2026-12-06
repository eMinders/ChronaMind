"""A discarded generation must say which provider call discarded it."""

from __future__ import annotations

import asyncio

import pytest

from chronamind_cognition.candidates import Predicate, Score
from evaluation.pilot.w5_pattern_publisher import Proposals


class _Failing:
    async def propose(self, passages: tuple[str, ...]) -> Predicate | None:
        raise ValueError("provider_http_429")

    async def score(self, predicate: Predicate, passage: str) -> Score:  # pragma: no cover - unused
        raise AssertionError("score must not be reached")


class _Scoring:
    async def propose(self, passages: tuple[str, ...]) -> Predicate | None:
        return Predicate(context="the coil charges", outcome="the line settles")

    async def score(self, predicate: Predicate, passage: str) -> Score:
        raise ValueError("ungrounded_score")


def test_a_failed_proposal_is_attributed_and_re_raised() -> None:
    proposals = Proposals(_Failing(), 3)
    with pytest.raises(ValueError, match="provider_http_429"):
        asyncio.run(proposals.propose(("a",)))
    # The engine reports only "abstained"; this is what lets the cell say why.
    assert proposals.failure is not None and proposals.failure.startswith("propose:ValueError:provider_http_429")


def test_a_failed_score_is_attributed_and_re_raised() -> None:
    proposals = Proposals(_Scoring(), 3)
    predicate = Predicate(context="the coil charges", outcome="the line settles")
    with pytest.raises(ValueError, match="ungrounded_score"):
        asyncio.run(proposals.score(predicate, "text"))
    assert proposals.failure is not None and proposals.failure.startswith("score:ValueError:ungrounded_score")


def test_a_clean_call_records_no_failure() -> None:
    class _Fine:
        async def propose(self, passages: tuple[str, ...]) -> Predicate | None:
            return Predicate(context="c", outcome="o")

        async def score(self, predicate: Predicate, passage: str) -> Score:
            return Score(state="outside_context", quote="")

    proposals = Proposals(_Fine(), 3)
    asyncio.run(proposals.propose(("a",)))
    assert proposals.failure is None

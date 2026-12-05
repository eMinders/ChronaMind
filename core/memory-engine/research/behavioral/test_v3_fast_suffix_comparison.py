"""Positive and adverse controls for the behavioral study instrument."""

from custom_memory_engine.api.facet_predicate import Observation
from research.behavioral.v3_fast_suffix_comparison import CASES, POLICIES, SLOT, proposal, score


def test_both_arms_observe_the_missing_opportunity() -> None:
    scope = "/u/example/"
    pair = [Observation(str(i), scope, SLOT, "blue") for i in range(2)]
    for policy in POLICIES:
        assert proposal(policy, pair, scope)
        assert proposal(policy, [*pair, None], scope) is None
        assert proposal(policy, [pair[0], pair[0]], scope) is None


def test_terminal_success_has_no_followup_and_change_latency_starts_at_onset() -> None:
    predictions: dict[str, list[str | None]] = {case.name: [None] * 7 for case in CASES}
    predictions["lasting-change"][3:5] = ["amber", "amber"]
    predictions["terminal-change"][-1] = "amber"
    scored = score(predictions)
    assert scored["median"] == 2 and scored["censored"] == len(scored["delays"]) - 1
    assert scored["counts"]["correct"] == 3

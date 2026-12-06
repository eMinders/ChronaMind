"""Positive and adverse controls on invented inputs for the state-filter edition."""

from collections import Counter

from research.behavioral.state_filter import ARMS, Case, Counts, decisions, delays, filter_value, roster, run


def test_both_policies_preserve_the_opportunity_clock() -> None:
    seen = ("blue", "blue", None, None)
    assert decisions(seen, ARMS[0]) == [None, "blue", None, None]
    assert decisions(seen, ARMS[1]) == [None, "blue", "blue", None]
    assert filter_value([None, "blue", None]) is None


def test_paired_paths_are_indistinguishable_through_the_gap() -> None:
    cases = roster()
    assert Counter(c.stratum for c in cases) == dict(
        stable_noise=32, durable_change=32, intermittent_change=32, hidden_gap=32
    )
    for left, right in zip(cases[96::2], cases[97::2], strict=True):
        end = left.paired_gap.stop
        assert left.seen[:end] == right.seen[:end]
        assert all(left.truth[i] != right.truth[i] for i in left.paired_gap)
        assert all(left.seen[i] is None for i in left.paired_gap)
        assert end == 24 or left.seen[end] is not None


def test_stale_is_a_wrong_answer_and_censored_transitions_remain_visible() -> None:
    case = Case("example", ("blue", "amber", "amber", "amber", "green"), ("blue", "amber", None, "amber", "green"))
    choices = [None, "amber", "blue", "amber", "green"]
    assert delays(case, choices) == [1, None]
    counts = Counts()
    for i in range(1, len(choices)):
        counts.add(choices[i], case.truth, i)
    assert counts == Counts(correct=3, wrong=1, stale=1, abstain=0)


def test_the_frozen_grid_scores_every_scheduled_decision() -> None:
    report = run()
    assert report["roster_sha256"] == "e1e9c459b0df652002712517885c68d844cf85dba79d89e986cf6834e9e549ce"
    for arm in ARMS:
        decisions = report["arms"][arm]["decisions"]
        assert decisions["all"]["total"] == 2944
        gap = decisions["paired_gap"]
        assert gap["total"] >= 32 * 3
        assert gap["total"] + decisions["other"]["total"] == 2944
        assert gap["correct"] <= gap["total"] / 2

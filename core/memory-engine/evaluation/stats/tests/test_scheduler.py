from collections.abc import Callable

import pytest

from evaluation.stats.clopper_pearson import cp_upper
from evaluation.stats.dependence import ClusterObservation
from evaluation.stats.scheduler import SchedulerCandidate, lifetime_failure_upper, scheduler_decisions


def crossing_probability(bound: Callable[[int, int], float], p: float, horizon: int) -> float:
    # Propagate only paths that have survived every earlier look. Stopping is the first crossing.
    survivors = [1.0]
    for n in range(1, horizon + 1):
        nxt = [0.0] * (n + 1)
        for k, mass in enumerate(survivors):
            nxt[k] += mass * (1 - p)
            nxt[k + 1] += mass * p
        survivors = [mass if bound(k, n) >= p else 0.0 for k, mass in enumerate(nxt)]
    return 1 - sum(survivors)


def test_lifetime_spending_controls_first_crossing_and_fixed_look_reuse_does_not() -> None:
    assert lifetime_failure_upper(0, 2, alpha=0.12) == pytest.approx(1 - 0.02**0.5)
    for p in (0.2, 0.5):
        assert crossing_probability(lifetime_failure_upper, p, 100) <= 0.025
        assert crossing_probability(cp_upper, p, 100) > 0.025
    for failed, completed in [(2, 1), (0, 0), (False, 1)]:
        with pytest.raises(ValueError):
            lifetime_failure_upper(failed, completed)


def test_scheduler_requires_fixed_family_and_lifetime_gates_on_the_same_evidence() -> None:
    def candidate(n: int, clean: bool = True) -> SchedulerCandidate:
        return SchedulerCandidate(
            candidate_id="a",
            refutation_attempts=3,
            negative_control_clean=clean,
            observations=tuple(ClusterObservation(cluster_id=str(i), outcome="support") for i in range(n)),
        )

    early = scheduler_decisions([candidate(40)])[0]
    assert early.family.admissible and early.lifetime_failure_upper > 0.1 and not early.admissible
    assert scheduler_decisions([candidate(200)])[0].admissible
    assert not scheduler_decisions([candidate(200, False)])[0].admissible
    rows = (
        ClusterObservation(cluster_id="a", outcome="counter"),
        ClusterObservation(cluster_id="a", outcome="undetermined"),
        ClusterObservation(cluster_id="b", outcome="support"),
    )
    clustered = scheduler_decisions(
        [SchedulerCandidate(candidate_id="x", observations=rows, refutation_attempts=3, negative_control_clean=True)]
    )[0]
    assert (clustered.failed_blocks, clustered.completed_blocks) == (1, 2)
    assert clustered.lifetime_failure_upper == lifetime_failure_upper(1, 2)

import json
from pathlib import Path

import pytest

from evaluation.stats.dependence import (
    ClusterObservation,
    assess_dependence,
    block_bootstrap_failure_upper,
    estimate_intraclass_correlation,
)


@pytest.mark.parametrize("ablation,failures,upper", [("P", 0, 1 - 0.025 ** (1 / 20)), ("A8", 40, 1.0)])
def test_measured_deletion_events_share_their_scenario_as_a_block(ablation: str, failures: int, upper: float) -> None:
    path = Path(__file__).resolve().parents[3] / "reports" / "deletion" / f"suite_d_dev_11ch_{ablation}.json"
    scenarios = json.loads(path.read_text())["scenarios"]
    evidence = [
        ClusterObservation(cluster_id=s["scenario_id"], outcome="counter" if e["leaked"] else "support")
        for s in scenarios
        for e in s["events"]
        if e["scored_in_primary"]
    ]
    r = assess_dependence(evidence)
    assert (r.raw_opportunity, r.raw_failures, r.n_clusters) == (80, failures, 20)
    assert r.naive_cp_upper < r.cluster_cp_upper
    assert r.conservative_failure_upper == r.cluster_cp_upper == pytest.approx(upper)
    assert r.block_bootstrap_upper == failures / 80


def test_perfect_correlation_reduces_to_two_trials_and_the_bootstrap_can_dominate() -> None:
    # Half the two-block resamples contain one failed block; a quarter contain two.
    rows = [
        ClusterObservation(cluster_id=str(i), outcome="undetermined" if i else "support")
        for i in range(2)
        for _ in range(3)
    ]
    r = assess_dependence(rows)
    assert (r.estimated_rho, r.conservative_rho, r.design_effect, r.effective_sample_size) == (1, 1, 3, 2)
    assert r.cluster_cp_upper == r.design_effect_cp_upper == pytest.approx((1 - 0.025) ** 0.5)
    assert r.conservative_failure_upper == r.block_bootstrap_upper == 1


def test_unequal_sizes_can_make_the_design_effect_bound_largest() -> None:
    sizes = [3, 3, 4, 18, 9, 19, 17, 13, 29, 3]
    failures = [0, 0, 0, 16, 0, 11, 0, 6, 22, 1]
    rows = [
        ClusterObservation(cluster_id=str(i), outcome="counter" if j < k else "support")
        for i, (n, k) in enumerate(zip(sizes, failures, strict=True))
        for j in range(n)
    ]
    r = assess_dependence(rows)
    assert r.design_effect_cp_upper > max(r.naive_cp_upper, r.cluster_cp_upper, r.block_bootstrap_upper)
    assert r.conservative_failure_upper == r.design_effect_cp_upper
    assert r.kish_cluster_size == pytest.approx(sum(n * n for n in sizes) / sum(sizes))


@pytest.mark.parametrize("clusters", [[[2]], [[0, 2]], [[False], [1]], [[0], []]])
def test_malformed_binary_clusters_fail_even_in_degenerate_branches(clusters: list[list[int]]) -> None:
    for function in (estimate_intraclass_correlation, block_bootstrap_failure_upper):
        with pytest.raises(ValueError):
            function(clusters)

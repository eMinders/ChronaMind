"""Aggregate boundaries, analytic posterior references, and seeded posterior stability."""

from datetime import date, timedelta

import numpy as np
import pytest

from evaluation.stats.pooling import DailyFacetCounts, facet_posterior

DAY = date(2026, 10, 1)


def counts(user: str, k: int, n: int, age: int = 0, facet: str = "length", profile: str = "P") -> DailyFacetCounts:
    return DailyFacetCounts(
        user=user, successes=k, opportunities=n, facet=facet, profile=profile, day=DAY - timedelta(days=age)
    )


def test_window_counts_distinct_other_users_in_the_same_profile_and_facet() -> None:
    history = [counts(str(i), 0, 1, 90) for i in range(9)]
    history += [
        counts("0", 0, 2, 1),
        counts("old", 2, 2, 91),
        counts("today", 2, 2),
        counts("future", 2, 2, -1),
        counts("target", 1, 1, 1),
        counts("other", 2, 2, 1, facet="tone"),
        counts("another", 2, 2, 1, profile="Q"),
        counts("empty", 0, 0, 1),
    ]
    target = counts("target", 1, 3)
    cold = facet_posterior(history, target)
    assert cold.cohort_size == 9 and not cold.pooled
    assert (cold.alpha, cold.beta, cold.mean) == (2, 3, 0.4)
    warm = facet_posterior([*history, counts("tenth", 0, 2, 1)], target)
    assert warm.pooled and warm.mu == pytest.approx(1 / 12) and warm.kappa == 20
    assert warm.mean == pytest.approx((1 + 20 / 12) / 23)


def test_heterogeneous_cohort_has_a_weaker_prior_and_subject_evidence_dominates_with_age() -> None:
    mixed = [counts(str(i), i % 2 * 4, 4, 1) for i in range(10)]
    homogeneous = [counts(str(i), 2, 4, 1) for i in range(10)]
    sparse = facet_posterior(mixed, counts("target", 0, 0))
    assert (sparse.cohort_size, sparse.mu, sparse.kappa) == (10, 0.5, 2)
    assert (sparse.credible_lower, sparse.credible_upper) == pytest.approx((0.025, 0.975))
    dense = facet_posterior(homogeneous, counts("target", 9000, 10000))
    assert dense == facet_posterior(list(reversed(homogeneous)), counts("target", 9000, 10000))
    assert dense.mean == pytest.approx(9010 / 10020)
    for seed in (7, 43):
        draws = np.random.default_rng(seed).beta(dense.alpha, dense.beta, 100_000)
        assert np.quantile(draws, [0.025, 0.975]) == pytest.approx(
            [dense.credible_lower, dense.credible_upper], abs=0.00015
        )


def test_pairs_identify_interior_concentration_and_singletons_do_not() -> None:
    rows = [counts(str(i), 1 if i < 5 else 3, 4, 1) for i in range(10)]
    # Increase within-user pair agreement with two observations per user at the extremes.
    rows[:2] = [counts(str(i), 0, 2, 1) for i in range(2)]
    posterior = facet_posterior(rows, counts("target", 0, 0))
    mu = 5.5 / 12
    cross = (4.5**2 - (3 * 0.25**2 + 5 * 0.75**2)) / 90
    assert posterior.mu == pytest.approx(mu)
    assert posterior.kappa == pytest.approx(mu * (1 - mu) / (0.25 - cross) - 1)
    assert not facet_posterior([counts(str(i), 1, 1, 1) for i in range(10)], counts("target", 0, 0)).pooled


def test_duplicate_daily_rows_and_impossible_counts_are_rejected() -> None:
    row = counts("a", 1, 1, 1)
    with pytest.raises(ValueError, match="duplicate_daily"):
        facet_posterior([row, row], counts("b", 0, 0))
    with pytest.raises(ValueError):
        counts("a", 2, 1)

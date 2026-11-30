"""Rolling empirical-Bayes priors from daily user-level facet counts (V2-D31)."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from math import fsum
from typing import Self

from pydantic import Field, model_validator
from scipy.special import betainccinv, betaincinv

from evaluation.stats.models import StatsRecord


class DailyFacetCounts(StatsRecord):
    """One scope's counts, aggregated by user, facet and reporting day."""

    profile: str
    facet: str
    user: str
    day: date
    successes: int = Field(ge=0)
    opportunities: int = Field(ge=0)

    @model_validator(mode="after")
    def balanced(self) -> Self:
        if self.successes > self.opportunities:
            raise ValueError("successes_exceed_opportunities")
        return self


class FacetPosterior(StatsRecord):
    cohort_size: int
    pooled: bool
    mu: float
    kappa: float
    alpha: float
    beta: float
    mean: float
    credible_lower: float
    credible_upper: float


def facet_posterior(history: Sequence[DailyFacetCounts], target: DailyFacetCounts) -> FacetPosterior:
    """Condition one user's supplied counts on a prior fitted to other users' preceding 90 days."""
    totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    seen: set[tuple[str, date]] = set()
    for row in history:
        if (row.profile, row.facet) != (target.profile, target.facet) or row.user == target.user:
            continue
        if not 1 <= (target.day - row.day).days <= 90:
            continue
        key = row.user, row.day
        if key in seen:
            raise ValueError("duplicate_daily_user_count")
        seen.add(key)
        if row.opportunities:
            totals[row.user][0] += row.successes
            totals[row.user][1] += row.opportunities
    users = len(totals)
    pairs = [(k, n) for k, n in totals.values() if n >= 2]
    pooled = users >= 10 and bool(pairs)
    mu, kappa = 0.5, 2.0
    if pooled:
        rates = [k / n for k, n in totals.values()]
        mu = (1 + fsum(rates)) / (2 + users)
        # Within-user pairs identify E[p²], unlike the square of a noisy observed rate.
        second = fsum(k * (k - 1) / (n * (n - 1)) for k, n in pairs) / len(pairs)
        cross = (fsum(rates) ** 2 - fsum(r * r for r in rates)) / (users * (users - 1))
        variance = max(0.0, second - cross)
        kappa = min(20.0, max(2.0, mu * (1 - mu) / variance - 1)) if variance else 20.0
    alpha = target.successes + mu * kappa
    beta = (target.opportunities - target.successes) + (1 - mu) * kappa
    return FacetPosterior(
        cohort_size=users,
        pooled=pooled,
        mu=mu,
        kappa=kappa,
        alpha=alpha,
        beta=beta,
        mean=alpha / (alpha + beta),
        credible_lower=float(betaincinv(alpha, beta, 0.025)),
        credible_upper=float(betainccinv(alpha, beta, 0.025)),
    )

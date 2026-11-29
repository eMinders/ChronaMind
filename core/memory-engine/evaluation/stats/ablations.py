"""Named statistical ablations used as positive controls (SD-006)."""

from __future__ import annotations

from pydantic import Field

from evaluation.stats.abstraction_metrics import TAIL_PROBABILITY
from evaluation.stats.clopper_pearson import cp_upper
from evaluation.stats.models import StatsRecord


class IgnoreUndeterminedResult(StatsRecord):
    """The superseded r2 rule, retained only to demonstrate its failure mode."""

    support: int = Field(ge=0)
    counter: int = Field(ge=0)
    undetermined: int = Field(ge=0)
    opportunity: int = Field(ge=1)
    confidence_lower: float = Field(ge=0.0, le=1.0)
    admissible_by_bound: bool
    ablation: str = "X-ignore-undetermined"


def ignore_undetermined_confidence_lower(
    counter: int,
    opportunity: int,
    *,
    tail_probability: float = TAIL_PROBABILITY,
) -> float:
    """Return r2's ``1 - CP_upper(k, o)`` confidence value.

    This deliberately credits every undetermined observation as a success. It is
    never used by the production admission predicate.
    """
    if isinstance(counter, bool) or not isinstance(counter, int) or counter < 0:
        raise ValueError("counter_count_invalid")
    if isinstance(opportunity, bool) or not isinstance(opportunity, int) or opportunity <= 0:
        raise ValueError("opportunity_count_must_be_positive")
    if counter > opportunity:
        raise ValueError("counter_count_exceeds_opportunity")
    return 1.0 - cp_upper(counter, opportunity, tail_probability=tail_probability)


def assess_ignore_undetermined(
    support: int,
    counter: int,
    undetermined: int,
    *,
    tau_confidence: float = 0.90,
    tail_probability: float = TAIL_PROBABILITY,
) -> IgnoreUndeterminedResult:
    """Evaluate the named r2 positive control on a three-state ledger."""
    counts = (support, counter, undetermined)
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in counts):
        raise ValueError("ledger_counts_must_be_nonnegative_integers")
    opportunity = sum(counts)
    if opportunity <= 0:
        raise ValueError("opportunity_count_must_be_positive")
    if isinstance(tau_confidence, bool) or not isinstance(tau_confidence, int | float) or not 0 < tau_confidence < 1:
        raise ValueError("threshold_out_of_range")
    lower = ignore_undetermined_confidence_lower(counter, opportunity, tail_probability=tail_probability)
    return IgnoreUndeterminedResult(
        support=support,
        counter=counter,
        undetermined=undetermined,
        opportunity=opportunity,
        confidence_lower=lower,
        admissible_by_bound=lower >= float(tau_confidence),
    )


__all__ = ["IgnoreUndeterminedResult", "assess_ignore_undetermined", "ignore_undetermined_confidence_lower"]

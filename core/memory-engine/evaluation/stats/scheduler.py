"""Lifetime scheduler limits at deterministic block-count looks, composed with admission and Holm."""

from collections.abc import Sequence

from pydantic import Field

from evaluation.stats.abstraction_metrics import TAIL_PROBABILITY
from evaluation.stats.admission import (
    DEFAULT_TAU_CONFIDENCE,
    ClosedTestingCandidate,
    ClosedTestingOutcome,
    closed_testing_admit,
)
from evaluation.stats.clopper_pearson import cp_upper
from evaluation.stats.dependence import ClusterObservation, DependenceReport, assess_dependence
from evaluation.stats.models import StatsRecord


class SchedulerCandidate(StatsRecord):
    candidate_id: str
    observations: tuple[ClusterObservation, ...] = Field(min_length=1)
    refutation_attempts: int = Field(ge=0)
    negative_control_clean: bool


class SchedulerDecision(StatsRecord):
    family: ClosedTestingOutcome
    dependence: DependenceReport
    completed_blocks: int
    failed_blocks: int
    lifetime_failure_upper: float
    admissible: bool


def lifetime_failure_upper(failed_blocks: int, completed_blocks: int, *, alpha: float = TAIL_PROBABILITY) -> float:
    """Spend alpha/[n(n+1)] at block count n. The union bound covers all positive integer looks."""
    if type(completed_blocks) is not int or completed_blocks < 1:
        raise ValueError("completed_blocks_required")
    if type(alpha) not in (int, float) or not 0 < alpha < 1:
        raise ValueError("invalid_lifetime_alpha")
    return cp_upper(
        failed_blocks, completed_blocks, tail_probability=alpha / (completed_blocks * (completed_blocks + 1))
    )


def scheduler_decisions(
    candidates: Sequence[SchedulerCandidate], *, tau_confidence: float = DEFAULT_TAU_CONFIDENCE, seed: int = 0
) -> tuple[SchedulerDecision, ...]:
    """Evaluate one complete family at the current prefix of each candidate's immutable block history."""
    family = []
    evidence = []
    for candidate in candidates:
        rows = candidate.observations
        dep = assess_dependence(rows, seed=seed)
        failed = len({row.cluster_id for row in rows if row.outcome != "support"})
        upper = lifetime_failure_upper(failed, dep.n_clusters)
        family.append(
            ClosedTestingCandidate(
                candidate_id=candidate.candidate_id,
                support=sum(r.outcome == "support" for r in rows),
                counter=sum(r.outcome == "counter" for r in rows),
                undetermined=sum(r.outcome == "undetermined" for r in rows),
                refutation_attempts=candidate.refutation_attempts,
                negative_control_clean=candidate.negative_control_clean,
                effective_opportunity=dep.effective_sample_size,
            )
        )
        evidence.append((dep, failed, upper))
    outcomes = closed_testing_admit(family, tau_confidence=tau_confidence)
    return tuple(
        SchedulerDecision(
            family=outcome,
            dependence=dep,
            completed_blocks=dep.n_clusters,
            failed_blocks=failed,
            lifetime_failure_upper=upper,
            admissible=(
                outcome.admissible
                and dep.conservative_confidence_lower >= tau_confidence
                and 1 - upper >= tau_confidence
            ),
        )
        for outcome, (dep, failed, upper) in zip(outcomes, evidence, strict=True)
    )

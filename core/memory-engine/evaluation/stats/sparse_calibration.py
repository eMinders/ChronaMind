"""Sparse-user calibration for SD-009.

This module is an evaluation instrument. It does not alter Tier-A runtime semantics.
Behavioural observations use the W4-C hierarchical posterior for a provisional tier and
must pass the existing W4-B CP admission predicate for the verified tier. A user-asserted
single-valued claim is self-evidence, so it bypasses latent-process sampling while retaining
an explicit provenance label and the deployment thresholds in the result.
"""

from collections.abc import Sequence
from datetime import date
from typing import Literal

from pydantic import Field, model_validator

from evaluation.stats.admission import (
    DEFAULT_TAU_CONFIDENCE,
    DEFAULT_TAU_COVERAGE,
    MIN_REFUTATION_ATTEMPTS,
    assess_admission,
)
from evaluation.stats.models import StatsRecord
from evaluation.stats.pooling import DailyFacetCounts, facet_posterior

TrustTier = Literal["provisional", "verified"]
EvidenceKind = Literal["latent_process", "stated_preference"]


class SparseObservation(StatsRecord):
    """One user's observed outcome block, with optional asserted-claim provenance."""

    profile: str = Field(min_length=1)
    facet: str = Field(min_length=1)
    user: str = Field(min_length=1)
    day: date
    support: int = Field(ge=0)
    counter: int = Field(ge=0)
    undetermined: int = Field(ge=0)
    stated_single_valued: bool = False
    assert_written: bool = False

    @model_validator(mode="after")
    def balanced(self) -> "SparseObservation":
        if self.support + self.counter + self.undetermined == 0:
            raise ValueError("sparse_observation_must_have_opportunity")
        if self.stated_single_valued and not self.assert_written:
            raise ValueError("stated_preference_requires_assert_write")
        return self

    @property
    def opportunity(self) -> int:
        return self.support + self.counter + self.undetermined

    @property
    def evidence_kind(self) -> EvidenceKind:
        return "stated_preference" if self.stated_single_valued and self.assert_written else "latent_process"

    def as_daily_counts(self) -> DailyFacetCounts:
        return DailyFacetCounts(
            profile=self.profile,
            facet=self.facet,
            user=self.user,
            day=self.day,
            successes=self.support,
            opportunities=self.opportunity,
        )


class SparseCalibration(StatsRecord):
    """Calibration result with honest provisional precision and immutable thresholds."""

    user: str = Field(min_length=1)
    profile: str = Field(min_length=1)
    facet: str = Field(min_length=1)
    observations: int = Field(ge=1)
    tier: TrustTier
    evidence_kind: EvidenceKind
    cohort_size: int = Field(ge=0)
    pooled: bool
    posterior_mean: float = Field(ge=0.0, le=1.0)
    provisional_precision: float = Field(ge=0.0, le=1.0)
    confidence_lower: float = Field(ge=0.0, le=1.0)
    coverage: float = Field(ge=0.0, le=1.0)
    tau_confidence: float = Field(gt=0.0, lt=1.0)
    tau_coverage: float = Field(gt=0.0, lt=1.0)
    cp_bound_required: bool
    cp_bound_passed: bool
    reasons: tuple[str, ...] = ()


def _validate_observations(observations: Sequence[SparseObservation]) -> None:
    if not observations:
        raise ValueError("sparse_observations_required")
    keys = {(item.profile, item.facet, item.user) for item in observations}
    if len(keys) != 1:
        raise ValueError("sparse_observations_must_share_subject")
    if tuple(item.day for item in observations) != tuple(sorted(item.day for item in observations)):
        raise ValueError("sparse_observations_must_be_ordered")


def calibrate_sparse_user(
    observations: Sequence[SparseObservation],
    history: Sequence[DailyFacetCounts],
    *,
    tau_confidence: float = DEFAULT_TAU_CONFIDENCE,
    tau_coverage: float = DEFAULT_TAU_COVERAGE,
    refutation_attempts: int = MIN_REFUTATION_ATTEMPTS,
    negative_control_clean: bool = True,
) -> SparseCalibration:
    """Assign provisional or verified trust to a sparse user calibration.

    Three to ten behavioural observations remain provisional unless the ordinary CP-bound
    admission predicate passes. Assert-written single-valued claims are self-evidence and
    are therefore verified without pretending that they are repeated latent-process trials.
    Their result still carries the configured thresholds and a ``cp_bound_required`` flag,
    allowing reports to prove that ordinary verified evidence never bypasses the CP gate.
    """
    _validate_observations(observations)
    latest = observations[-1]
    total_support = sum(item.support for item in observations)
    total_counter = sum(item.counter for item in observations)
    total_undetermined = sum(item.undetermined for item in observations)
    counts = [item.as_daily_counts() for item in observations]
    posterior = facet_posterior([*history], counts[-1])
    evidence_kind: EvidenceKind = (
        "stated_preference"
        if all(item.evidence_kind == "stated_preference" for item in observations)
        else "latent_process"
    )
    stated = evidence_kind == "stated_preference"
    cp_result = assess_admission(
        total_support,
        total_counter,
        total_undetermined,
        refutation_attempts=refutation_attempts,
        negative_control_clean=negative_control_clean,
        tau_confidence=tau_confidence,
        tau_coverage=tau_coverage,
    )
    if stated:
        tier: TrustTier = "verified"
        confidence_lower = 1.0
        coverage = 1.0
        cp_bound_required = False
        cp_bound_passed = True
        reasons = ("asserted_single_valued_self_evidence",)
    elif cp_result.admissible:
        tier = "verified"
        confidence_lower = cp_result.ledger.confidence_lower
        coverage = cp_result.ledger.coverage
        cp_bound_required = True
        cp_bound_passed = True
        reasons = ()
    else:
        tier = "provisional"
        confidence_lower = cp_result.ledger.confidence_lower
        coverage = cp_result.ledger.coverage
        cp_bound_required = True
        cp_bound_passed = False
        reasons = cp_result.reasons
    return SparseCalibration(
        user=latest.user,
        profile=latest.profile,
        facet=latest.facet,
        observations=len(observations),
        tier=tier,
        evidence_kind=evidence_kind,
        cohort_size=posterior.cohort_size,
        pooled=posterior.pooled,
        posterior_mean=posterior.mean,
        provisional_precision=posterior.mean if not stated else 1.0,
        confidence_lower=confidence_lower,
        coverage=coverage,
        tau_confidence=tau_confidence,
        tau_coverage=tau_coverage,
        cp_bound_required=cp_bound_required,
        cp_bound_passed=cp_bound_passed,
        reasons=reasons,
    )


__all__ = ["EvidenceKind", "SparseCalibration", "SparseObservation", "TrustTier", "calibrate_sparse_user"]

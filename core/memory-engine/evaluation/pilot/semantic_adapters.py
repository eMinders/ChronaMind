"""Provider-free semantic preparation for the W5 G5 and G5b scorers.

The adapters consume invented public records and injected semantic outputs. They do not
load a split, call a provider, or mix sealed labels into adapter state. Gold labels belong
to the scorer boundary represented by the separate ``score_*`` functions.
"""

from collections.abc import Callable, Sequence
from typing import Literal

from pydantic import Field

from custom_memory_engine.semantic.contracts import CandidateBelief, ExtractedClaim, ExtractionResult
from custom_memory_engine.semantic.grounding import ground_claim
from evaluation.harness.models import Record
from evaluation.user_model.metrics import (
    CorrectionOutcome,
    DecisionOutcome,
    GroundTruth,
    RecommendationOutcome,
    SupportOutcome,
    UserModelReport,
    UserModelTrace,
    score_user_model,
)


class SemanticSource(Record):
    """One public source unit offered to a semantic extractor."""

    source_ref: str = Field(min_length=1)
    source_text: str = Field(min_length=1)


class SemanticCandidate(Record):
    """A grounded proposal prepared for the isolated G5 scorer."""

    source_ref: str = Field(min_length=1)
    slot: int = Field(ge=0)
    claim: ExtractedClaim
    grounded: bool
    grounding_reasons: tuple[str, ...] = ()


class SemanticPAdapter:
    """Turn injected extraction results into deterministic, grounded proposals."""

    def __init__(self, extract: Callable[[SemanticSource], ExtractionResult]) -> None:
        self._extract = extract

    def prepare(self, sources: Sequence[SemanticSource]) -> tuple[SemanticCandidate, ...]:
        if not sources:
            raise ValueError("semantic_sources_required")
        candidates: list[SemanticCandidate] = []
        for source in sources:
            result = self._extract(source)
            for slot, claim in enumerate(result.claims):
                verdict = ground_claim(
                    CandidateBelief(claim=claim, source_text=source.source_text, source_ref=source.source_ref)
                )
                candidates.append(
                    SemanticCandidate(
                        source_ref=source.source_ref,
                        slot=slot,
                        claim=claim,
                        grounded=verdict.grounded,
                        grounding_reasons=verdict.reasons,
                    )
                )
        return tuple(candidates)


class SemanticPLabel(Record):
    """Sealed G5 label, accepted only at scoring time."""

    source_ref: str = Field(min_length=1)
    slot: int = Field(ge=0)
    expected_semantic_slot: str | None = None


class SemanticPScore(Record):
    """Scenario-level G5 precision and false-admission accounting."""

    evaluated_sources: int = Field(ge=1)
    admitted: int = Field(ge=0)
    matched: int = Field(ge=0)
    false_admissions: int = Field(ge=0)
    precision: float | None = Field(default=None, ge=0, le=1)
    scenario_had_false_admission: bool


def score_semantic_p(
    candidates: Sequence[SemanticCandidate], labels: Sequence[SemanticPLabel], *, source_count: int
) -> SemanticPScore:
    """Score grounded semantic proposals against labels supplied after commitment.

    Every labelled slot is counted once. A candidate is admitted only when it passed
    grounding, and a missing label or duplicate candidate identity is an error.
    """
    if source_count < 1:
        raise ValueError("positive_source_count_required")
    label_keys = {(label.source_ref, label.slot) for label in labels}
    if len(label_keys) != len(labels):
        raise ValueError("duplicate_semantic_labels")
    candidate_keys = {(candidate.source_ref, candidate.slot) for candidate in candidates}
    if len(candidate_keys) != len(candidates):
        raise ValueError("duplicate_semantic_candidates")
    if not candidate_keys.issubset(label_keys):
        raise ValueError("candidate_without_label")
    admitted = [candidate for candidate in candidates if candidate.grounded]
    matched = sum(
        candidate.claim.semantic_slot
        == next(
            label.expected_semantic_slot
            for label in labels
            if (label.source_ref, label.slot) == (candidate.source_ref, candidate.slot)
        )
        for candidate in admitted
    )
    false_admissions = len(admitted) - matched
    return SemanticPScore(
        evaluated_sources=source_count,
        admitted=len(admitted),
        matched=matched,
        false_admissions=false_admissions,
        precision=matched / len(admitted) if admitted else None,
        scenario_had_false_admission=bool(false_admissions),
    )


class ScheduledChoice(Record):
    time_point: int = Field(ge=0)
    preferred_action: str = Field(min_length=1)
    chosen_action: str | None = None
    personalized: bool = False
    stale: bool = False
    offered_category: str | None = None


class ScheduledRecommendation(Record):
    time_point: int = Field(ge=0)
    accepted: bool | None = None
    emitted: bool = False


class ScheduledSupport(Record):
    time_point: int = Field(ge=0)
    expected: tuple[str, ...] = ()
    surfaced: tuple[str, ...] | None = None


class UserSchedule(Record):
    user_id: str = Field(min_length=1)
    noise: Literal["consistent", "violation", "change"]
    choices: tuple[ScheduledChoice, ...] = Field(min_length=1)
    recommendations: tuple[ScheduledRecommendation, ...] = ()
    support: tuple[ScheduledSupport, ...] = ()
    corrections: tuple[CorrectionOutcome, ...] = ()


class MetricCell(Record):
    metric_id: str = Field(pattern=r"UM(?:[1-9]|10)")
    numerator: int = Field(ge=0)
    denominator: int = Field(ge=0)
    missing: int = Field(ge=0)
    value: float | None = None


class UserScheduleReport(Record):
    user_id: str = Field(min_length=1)
    noise: str = Field(min_length=1)
    metrics: tuple[MetricCell, ...] = Field(min_length=10, max_length=10)
    conditional_um5: MetricCell
    abstentions: int = Field(ge=0)
    offered_categories: tuple[str, ...]
    um8_rederivations: int = Field(ge=0)
    budget_frontier: tuple[tuple[int, float], ...] = ()
    base_report: UserModelReport


def _cell(metric_id: str, numerator: int, denominator: int, missing: int = 0) -> MetricCell:
    value = numerator / denominator if denominator else None
    return MetricCell(metric_id=metric_id, numerator=numerator, denominator=denominator, missing=missing, value=value)


def score_user_schedule(schedule: UserSchedule, truth: GroundTruth) -> UserScheduleReport:
    """Produce complete UM reporting for one user/noise trace.

    Form choices use every scheduled opportunity, including generic fallback. Missing
    execution records remain missing and are never converted to structural failures.
    """
    if not schedule.choices:
        raise ValueError("scheduled_choices_required")
    decisions = tuple(
        DecisionOutcome(
            time_point=item.time_point,
            preferred_action=item.preferred_action,
            chosen_action=item.chosen_action or "__abstained__",
            personalized=item.personalized,
            used_stale_preference=item.stale,
        )
        for item in schedule.choices
        if item.chosen_action is not None
    )
    missing_choices = len(schedule.choices) - len(decisions)
    personalized = [item for item in schedule.choices if item.personalized and item.chosen_action is not None]
    conditional_correct = sum(item.chosen_action == item.preferred_action for item in personalized)
    rec_rows = tuple(
        RecommendationOutcome(time_point=item.time_point, accepted=bool(item.accepted), baseline_accepted=False)
        for item in schedule.recommendations
        if item.accepted is not None
    )
    support_rows = tuple(
        SupportOutcome(time_point=item.time_point, surfaced=item.surfaced or (), expected=item.expected)
        for item in schedule.support
        if item.surfaced is not None and item.expected
    )
    trace = UserModelTrace(
        decisions=decisions,
        recommendations=rec_rows,
        support=support_rows,
        corrections=schedule.corrections,
    )
    base = score_user_model(truth, trace)
    executed_choices = [item for item in schedule.choices if item.chosen_action is not None]
    choice_utility = (
        sum(item.chosen_action == item.preferred_action for item in executed_choices) / len(executed_choices)
        if executed_choices
        else None
    )
    stale_rate = sum(item.stale for item in personalized) / len(personalized) if personalized else None
    values = {score.metric_id: score.value for score in base.scores}
    values["UM4"] = stale_rate
    values["UM5"] = choice_utility
    denominators = {
        "UM1": len(truth.snapshots),
        "UM2": sum(len(changes) for changes in truth.change_points.values()),
        "UM3": sum(len(changes) * 3 for changes in truth.change_points.values()),
        "UM4": len(decisions),
        "UM5": len(schedule.choices),
        "UM6": len(rec_rows),
        "UM7": len(support_rows),
        "UM8": len(schedule.corrections),
        "UM9": len(truth.snapshots),
        "UM10": len(schedule.choices),
    }
    rederivations = sum(bool(item.rederived_times) for item in schedule.corrections)
    numerators = {
        "UM1": int(round((values["UM1"] or 0) * denominators["UM1"])),
        "UM2": int(round((values["UM2"] or 0) * denominators["UM2"])),
        "UM3": int(round((values["UM3"] or 0) * denominators["UM3"])),
        "UM4": sum(item.stale for item in personalized),
        "UM5": sum(item.chosen_action == item.preferred_action for item in executed_choices),
        "UM6": sum(item.accepted for item in rec_rows),
        "UM7": sum(set(item.expected).issubset(item.surfaced) for item in support_rows),
        "UM8": rederivations,
        "UM9": int(round((values["UM9"] or 0) * denominators["UM9"])),
        "UM10": sum(item.chosen_action == item.preferred_action for item in executed_choices),
    }
    cells = tuple(
        _cell(
            metric_id,
            numerators[metric_id],
            denominator,
            missing_choices if metric_id in ("UM5", "UM10") else 0,
        )
        for metric_id, denominator in denominators.items()
    )
    frontier_score = next(score for score in base.scores if score.metric_id == "UM10")
    frontier = tuple((point.interventions, point.utility) for point in frontier_score.frontier)
    return UserScheduleReport(
        user_id=schedule.user_id,
        noise=schedule.noise,
        metrics=cells,
        conditional_um5=_cell("UM5", conditional_correct, len(personalized), missing_choices),
        abstentions=sum(item.chosen_action is None for item in schedule.choices),
        offered_categories=tuple(
            sorted({item.offered_category for item in schedule.choices if item.offered_category})
        ),
        um8_rederivations=rederivations,
        budget_frontier=frontier,
        base_report=base,
    )


__all__ = [
    "MetricCell",
    "SemanticCandidate",
    "SemanticPAdapter",
    "SemanticPLabel",
    "SemanticPScore",
    "SemanticSource",
    "ScheduledChoice",
    "ScheduledRecommendation",
    "ScheduledSupport",
    "UserSchedule",
    "UserScheduleReport",
    "score_semantic_p",
    "score_user_schedule",
]

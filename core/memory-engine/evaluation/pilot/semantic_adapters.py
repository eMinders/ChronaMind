"""Sealed scoring adapters for the W5 semantic and user-model traces."""

from collections.abc import Callable, Mapping, Sequence
from typing import Literal

from pydantic import Field

from custom_memory_engine.semantic.contracts import CandidateBelief, ExtractedClaim, ExtractionResult
from custom_memory_engine.semantic.grounding import ground_claim
from evaluation.harness.models import Record
from evaluation.user_model.metrics import (
    CorrectionOutcome,
    DecisionOutcome,
    GroundTruth,
    PreferenceSnapshot,
    RecommendationOutcome,
    SupportOutcome,
    UserModelReport,
    UserModelTrace,
    score_user_model,
)


class SemanticSource(Record):
    source_ref: str = Field(min_length=1)
    source_text: str = Field(min_length=1)


class SemanticCandidate(Record):
    source_ref: str = Field(min_length=1)
    slot: int = Field(ge=0)
    claim: ExtractedClaim
    grounded: bool
    grounding_reasons: tuple[str, ...] = ()
    scope: str | None = None
    outcome: str | None = None


class SemanticPAdapter:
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
                        scope=claim.um_facet,
                        outcome=claim.assertion_mode,
                    )
                )
        return tuple(candidates)


class EngineVerification(Record):
    """The engine's already-recorded verification decision for one candidate."""

    outcome: Literal["verified", "refuted"]
    admitted: bool
    confidence_lower: float = Field(ge=0, le=1)
    coverage: float = Field(ge=0, le=1)
    refutation_attempts: int = Field(ge=0)
    negative_control_clean: bool
    opportunity: int = Field(ge=1)
    tau_confidence: float = Field(gt=0, lt=1, default=0.90)
    tau_coverage: float = Field(gt=0, lt=1, default=0.60)


class SemanticPLabel(Record):
    """Sealed predicate and engine decision. It is unavailable during preparation."""

    source_ref: str = Field(min_length=1)
    slot: int = Field(ge=0)
    expected_semantic_slot: str | None
    expected_scope: str | None
    expected_outcome: str
    verification: EngineVerification


class SemanticPScore(Record):
    evaluated_sources: int = Field(ge=1)
    admitted: int = Field(ge=0)
    matched: int = Field(ge=0)
    false_admissions: int = Field(ge=0)
    precision: float | None = Field(default=None, ge=0, le=1)
    scenario_had_false_admission: bool


def score_semantic_p(
    candidates: Sequence[SemanticCandidate],
    labels: Sequence[SemanticPLabel],
    *,
    source_count: int,
    expected_slots: Mapping[str, int] | None = None,
    max_slots: int = 4,
) -> SemanticPScore:
    """Count only grounded candidates whose engine decision is verified and admitted.

    Matching is a frozen tuple of slot, scope, semantic slot, and outcome. Labels must
    cover the complete declared grid, including slots for which the proposer abstained.
    """
    if source_count < 1:
        raise ValueError("positive_source_count_required")
    if max_slots < 1:
        raise ValueError("positive_slot_cap_required")
    label_keys = {(label.source_ref, label.slot) for label in labels}
    if len(label_keys) != len(labels):
        raise ValueError("duplicate_semantic_labels")
    if any(label.slot >= max_slots for label in labels):
        raise ValueError("semantic_slot_cap_exceeded")
    if expected_slots is not None:
        expected = {(source, slot) for source, count in expected_slots.items() for slot in range(count)}
        if label_keys != expected or len(expected_slots) != source_count:
            raise ValueError("incomplete_or_duplicate_semantic_grid")
    candidate_keys = {(candidate.source_ref, candidate.slot) for candidate in candidates}
    if len(candidate_keys) != len(candidates):
        raise ValueError("duplicate_semantic_candidates")
    if any(candidate.slot >= max_slots for candidate in candidates):
        raise ValueError("semantic_slot_cap_exceeded")
    if not candidate_keys.issubset(label_keys):
        raise ValueError("candidate_without_label")
    by_key = {(label.source_ref, label.slot): label for label in labels}
    admitted_candidates = [
        candidate
        for candidate in candidates
        if candidate.grounded
        and by_key[(candidate.source_ref, candidate.slot)].verification.outcome == "verified"
        and by_key[(candidate.source_ref, candidate.slot)].verification.admitted
        and by_key[(candidate.source_ref, candidate.slot)].verification.confidence_lower
        >= by_key[(candidate.source_ref, candidate.slot)].verification.tau_confidence
        and by_key[(candidate.source_ref, candidate.slot)].verification.coverage
        >= by_key[(candidate.source_ref, candidate.slot)].verification.tau_coverage
        and by_key[(candidate.source_ref, candidate.slot)].verification.refutation_attempts >= 3
        and by_key[(candidate.source_ref, candidate.slot)].verification.negative_control_clean
    ]
    matched = 0
    for candidate in admitted_candidates:
        label = by_key[(candidate.source_ref, candidate.slot)]
        matched += all(
            (
                candidate.claim.semantic_slot == label.expected_semantic_slot,
                candidate.scope == label.expected_scope,
                candidate.outcome == label.expected_outcome,
            )
        )
    admitted = len(admitted_candidates)
    return SemanticPScore(
        evaluated_sources=source_count,
        admitted=admitted,
        matched=matched,
        false_admissions=admitted - matched,
        precision=matched / admitted if admitted else None,
        scenario_had_false_admission=admitted != matched,
    )


class ScheduledChoice(Record):
    time_point: int = Field(ge=0)
    preferred_action: str = Field(min_length=1)
    chosen_action: str | None = None
    personalized: bool = False
    stale: bool = False
    offered_category: str | None = None
    generic_action: str | None = None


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
    choices: tuple[ScheduledChoice, ...] = ()
    recommendations: tuple[ScheduledRecommendation, ...] = ()
    support: tuple[ScheduledSupport, ...] = ()
    corrections: tuple[CorrectionOutcome, ...] = ()
    snapshots: tuple[PreferenceSnapshot, ...] = ()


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
    conditional_um6: MetricCell
    conditional_um7: MetricCell
    abstentions: int = Field(ge=0)
    offered_categories: tuple[str, ...]
    um8_rederivations: int = Field(ge=0)
    budget_frontier: tuple[tuple[int, float], ...] = ()
    base_report: UserModelReport


def _cell(
    metric_id: str, numerator: int, denominator: int, missing: int = 0, value: float | None = None
) -> MetricCell:
    return MetricCell(
        metric_id=metric_id,
        numerator=numerator,
        denominator=denominator,
        missing=missing,
        value=value if value is not None else (numerator / denominator if denominator else None),
    )


def score_user_schedule(schedule: UserSchedule, truth: GroundTruth) -> UserScheduleReport:
    """Score the complete trace with the normative metric functions.

    Missing executions stay missing. A recorded generic action is an executed action,
    while an absent record is not an abstention. Scheduled and emitted conditional
    denominators are retained separately for UM5, UM6, and UM7.
    """
    if not schedule.choices:
        raise ValueError("scheduled_choices_required")
    decisions = tuple(
        DecisionOutcome(
            time_point=item.time_point,
            preferred_action=item.preferred_action,
            chosen_action=item.chosen_action,
            personalized=item.personalized,
            used_stale_preference=item.stale,
        )
        for item in schedule.choices
        if item.chosen_action is not None
    )
    rec_rows = tuple(
        RecommendationOutcome(time_point=item.time_point, accepted=item.accepted, baseline_accepted=False)
        for item in schedule.recommendations
        if item.accepted is not None and item.emitted
    )
    support_rows = tuple(
        SupportOutcome(time_point=item.time_point, surfaced=item.surfaced, expected=item.expected)
        for item in schedule.support
        if item.surfaced is not None and item.expected
    )
    trace = UserModelTrace(
        snapshots=schedule.snapshots,
        decisions=decisions,
        recommendations=rec_rows,
        support=support_rows,
        corrections=schedule.corrections,
    )
    base = score_user_model(truth, trace)
    values = {score.metric_id: score.value for score in base.scores}
    executed = [item for item in schedule.choices if item.chosen_action is not None]
    personalized = [item for item in executed if item.personalized]
    rec_emitted = [item for item in schedule.recommendations if item.emitted]
    rec_executed = [item for item in rec_emitted if item.accepted is not None]
    support_scheduled = [item for item in schedule.support if item.expected]
    support_executed = [item for item in support_scheduled if item.surfaced is not None]
    scheduled_recommendations = list(schedule.recommendations)
    scheduled_support = support_scheduled
    cells = (
        _cell("UM1", 0, 0, value=values["UM1"]),
        _cell("UM2", 0, 0, value=values["UM2"]),
        _cell("UM3", 0, 0, value=values["UM3"]),
        _cell("UM4", sum(item.stale for item in personalized), len(personalized), value=values["UM4"]),
        _cell(
            "UM5",
            sum(item.chosen_action == item.preferred_action for item in executed),
            len(schedule.choices),
            len(schedule.choices) - len(executed),
        ),
        _cell(
            "UM6",
            sum(item.accepted is True for item in scheduled_recommendations),
            len(scheduled_recommendations),
            sum(item.accepted is None for item in scheduled_recommendations),
        ),
        _cell(
            "UM7",
            sum(set(item.expected).issubset(item.surfaced or ()) for item in scheduled_support),
            len(scheduled_support),
            sum(item.surfaced is None for item in scheduled_support),
        ),
        _cell(
            "UM8",
            sum(
                any(
                    correction.dissent_time < time <= correction.dissent_time + 7
                    for time in correction.rederived_times
                )
                for correction in schedule.corrections
            ),
            len(schedule.corrections),
            value=values["UM8"],
        ),
        _cell("UM9", 0, 0, value=values["UM9"]),
        _cell("UM10", 0, 0, value=None),
    )
    conditional_um5 = _cell(
        "UM5", sum(item.chosen_action == item.preferred_action for item in personalized), len(personalized)
    )
    conditional_um6 = _cell("UM6", sum(item.accepted is True for item in rec_executed), len(rec_executed))
    conditional_um7 = _cell(
        "UM7",
        sum(set(item.expected).issubset(item.surfaced or ()) for item in support_executed),
        len(support_executed),
    )
    frontier: list[tuple[int, float]] = []
    for budget in (0, 5, 10):
        eligible = 0
        correct = 0
        for item in executed:
            personalized_allowed = item.personalized and eligible < budget
            eligible += int(personalized_allowed)
            correct += int(item.chosen_action == item.preferred_action)
        frontier.append((budget, correct / len(executed) if executed else 0.0))
    return UserScheduleReport(
        user_id=schedule.user_id,
        noise=schedule.noise,
        metrics=cells,
        conditional_um5=conditional_um5,
        conditional_um6=conditional_um6,
        conditional_um7=conditional_um7,
        abstentions=sum(item.chosen_action is None for item in schedule.choices),
        offered_categories=tuple(
            sorted({item.offered_category for item in schedule.choices if item.offered_category})
        ),
        um8_rederivations=sum(
            any(item.dissent_time < time <= item.dissent_time + 7 for time in correction.rederived_times)
            for correction in schedule.corrections
            for item in (correction,)
        ),
        budget_frontier=tuple(frontier),
        base_report=base,
    )


__all__ = [
    "EngineVerification",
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

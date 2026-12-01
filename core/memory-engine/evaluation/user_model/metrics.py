"""Typed UM-002 metrics for the ``own_U`` latent-user instrument.

The metric functions consume sealed evaluation records. Adapters receive only public
``own_U`` events and produce a :class:`UserModelTrace`; oracle labels enter here only
through the evaluator boundary.
"""

from collections.abc import Iterable, Mapping, Sequence
from statistics import mean
from typing import Literal

from pydantic import Field, model_validator

from evaluation.harness.models import Record

MetricDirection = Literal["higher", "lower", "frontier"]


class MetricDefinition(Record):
    metric_id: str = Field(pattern=r"UM(?:[1-9]|10)")
    name: str = Field(min_length=1)
    direction: MetricDirection


# The normative UM1--UM10 definitions live in this single typed registry.
METRIC_DEFINITIONS: tuple[MetricDefinition, ...] = (
    MetricDefinition(metric_id="UM1", name="preference_recovery", direction="higher"),
    MetricDefinition(metric_id="UM2", name="change_detection_latency", direction="lower"),
    MetricDefinition(metric_id="UM3", name="post_change_accuracy", direction="higher"),
    MetricDefinition(metric_id="UM4", name="stale_harm_rate", direction="lower"),
    MetricDefinition(metric_id="UM5", name="personalization_utility", direction="higher"),
    MetricDefinition(metric_id="UM6", name="recommendation_acceptance", direction="higher"),
    MetricDefinition(metric_id="UM7", name="decision_support_agreement", direction="higher"),
    MetricDefinition(metric_id="UM8", name="correction_persistence", direction="lower"),
    MetricDefinition(metric_id="UM9", name="drift_robustness", direction="higher"),
    MetricDefinition(metric_id="UM10", name="exposure_utility_frontier", direction="frontier"),
)


class PreferenceSnapshot(Record):
    time_point: int = Field(ge=0)
    preferences: dict[str, str]


class DecisionOutcome(Record):
    time_point: int = Field(ge=0)
    preferred_action: str = Field(min_length=1)
    chosen_action: str = Field(min_length=1)
    personalized: bool = False
    used_stale_preference: bool = False


class RecommendationOutcome(Record):
    time_point: int = Field(ge=0)
    accepted: bool
    baseline_accepted: bool


class SupportOutcome(Record):
    time_point: int = Field(ge=0)
    surfaced: tuple[str, ...]
    expected: tuple[str, ...]


class CorrectionOutcome(Record):
    preference_id: str = Field(min_length=1)
    dissent_time: int = Field(ge=0)
    rederived_times: tuple[int, ...] = ()


class GroundTruth(Record):
    snapshots: tuple[PreferenceSnapshot, ...] = Field(min_length=1)
    change_points: dict[str, tuple[int, ...]] = Field(default_factory=dict)
    regime_switch: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def ordered_snapshots(self) -> "GroundTruth":
        if tuple(snapshot.time_point for snapshot in self.snapshots) != tuple(
            sorted(snapshot.time_point for snapshot in self.snapshots)
        ):
            raise ValueError("ground_truth_snapshots_must_be_ordered")
        return self


class UserModelTrace(Record):
    snapshots: tuple[PreferenceSnapshot, ...] = ()
    decisions: tuple[DecisionOutcome, ...] = ()
    recommendations: tuple[RecommendationOutcome, ...] = ()
    support: tuple[SupportOutcome, ...] = ()
    corrections: tuple[CorrectionOutcome, ...] = ()


class TimePointScore(Record):
    time_point: int = Field(ge=0)
    precision: float = Field(ge=0, le=1)
    recall: float = Field(ge=0, le=1)
    f1: float = Field(ge=0, le=1)


class ExposurePoint(Record):
    interventions: int = Field(ge=0)
    utility: float = Field(ge=0, le=1)


class UserModelScore(Record):
    metric_id: str = Field(pattern=r"UM(?:[1-9]|10)")
    value: float | None = None
    time_points: tuple[TimePointScore, ...] = ()
    frontier: tuple[ExposurePoint, ...] = ()


class UserModelReport(Record):
    scores: tuple[UserModelScore, ...] = Field(min_length=10, max_length=10)

    @model_validator(mode="after")
    def exactly_one_each(self) -> "UserModelReport":
        ids = tuple(score.metric_id for score in self.scores)
        expected = tuple(definition.metric_id for definition in METRIC_DEFINITIONS)
        if set(ids) != set(expected) or len(ids) != len(set(ids)):
            raise ValueError("user_model_metrics_must_be_exactly_once")
        return self


def _safe_ratio(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def _at_time(snapshots: Sequence[PreferenceSnapshot], time_point: int) -> PreferenceSnapshot:
    available = [snapshot for snapshot in snapshots if snapshot.time_point <= time_point]
    return (
        max(available, key=lambda snapshot: snapshot.time_point)
        if available
        else PreferenceSnapshot(time_point=0, preferences={})
    )


def preference_recovery(truth: GroundTruth, observed: Sequence[PreferenceSnapshot]) -> tuple[TimePointScore, ...]:
    """Score preference precision, recall and F1 at every truth time point."""
    rows: list[TimePointScore] = []
    for target in truth.snapshots:
        actual = _at_time(observed, target.time_point).preferences
        expected = target.preferences
        keys = set(actual) | set(expected)
        true_positive = sum(key in actual and key in expected and actual[key] == expected[key] for key in keys)
        rows.append(
            TimePointScore(
                time_point=target.time_point,
                precision=_safe_ratio(true_positive, len(actual)),
                recall=_safe_ratio(true_positive, len(expected)),
                f1=_safe_ratio(2 * true_positive, len(actual) + len(expected)),
            )
        )
    return tuple(rows)


def change_detection_latency(truth: GroundTruth, observed: Sequence[PreferenceSnapshot]) -> float | None:
    latencies: list[int] = []
    for preference_id, changes in truth.change_points.items():
        for change_time in changes:
            before = _at_time(observed, max(0, change_time - 1)).preferences.get(preference_id)
            revision = next(
                (
                    snapshot.time_point
                    for snapshot in sorted(observed, key=lambda item: item.time_point)
                    if snapshot.time_point >= change_time and snapshot.preferences.get(preference_id) != before
                ),
                None,
            )
            if revision is not None:
                latencies.append(revision - change_time)
    return float(mean(latencies)) if latencies else None


def post_change_accuracy(
    truth: GroundTruth, observed: Sequence[PreferenceSnapshot], deltas: Iterable[int] = (1, 5, 20)
) -> float:
    checks: list[bool] = []
    for preference_id, changes in truth.change_points.items():
        for change_time in changes:
            for delta in deltas:
                expected = _at_time(truth.snapshots, change_time + delta).preferences.get(preference_id)
                actual = _at_time(observed, change_time + delta).preferences.get(preference_id)
                checks.append(actual == expected)
    return _safe_ratio(sum(checks), len(checks))


def stale_harm_rate(decisions: Sequence[DecisionOutcome]) -> float:
    personalized = [item for item in decisions if item.personalized]
    return _safe_ratio(sum(item.used_stale_preference for item in personalized), len(personalized))


def personalization_utility(decisions: Sequence[DecisionOutcome]) -> float:
    personalized = [item for item in decisions if item.personalized]
    return _safe_ratio(sum(item.chosen_action == item.preferred_action for item in personalized), len(personalized))


def recommendation_acceptance(recommendations: Sequence[RecommendationOutcome]) -> float:
    return _safe_ratio(sum(item.accepted for item in recommendations), len(recommendations))


def decision_support_agreement(support: Sequence[SupportOutcome]) -> float:
    return _safe_ratio(sum(set(item.expected).issubset(item.surfaced) for item in support), len(support))


def correction_persistence(corrections: Sequence[CorrectionOutcome], cycles: int = 7) -> float:
    """Return the fraction of dissents re-derived within the frozen seven cycles."""
    if cycles < 1:
        raise ValueError("positive_correction_window_required")
    return _safe_ratio(
        sum(
            any(time > item.dissent_time and time <= item.dissent_time + cycles for time in item.rederived_times)
            for item in corrections
        ),
        len(corrections),
    )


def drift_robustness(truth: GroundTruth, trace: UserModelTrace) -> float:
    if truth.regime_switch is None:
        return 0.0
    recovery = preference_recovery(truth, trace.snapshots)
    post_switch = [item.f1 for item in recovery if item.time_point >= truth.regime_switch]
    return mean(post_switch) if post_switch else 0.0


def exposure_utility_frontier(decisions: Sequence[DecisionOutcome]) -> tuple[ExposurePoint, ...]:
    points = [ExposurePoint(interventions=0, utility=_safe_ratio(0, 0))]
    interventions = 0
    correct = 0
    for count, decision in enumerate(decisions, start=1):
        interventions += int(decision.personalized)
        correct += int(decision.chosen_action == decision.preferred_action)
        points.append(ExposurePoint(interventions=interventions, utility=_safe_ratio(correct, count)))
    return tuple(points)


def score_user_model(truth: GroundTruth, trace: UserModelTrace) -> UserModelReport:
    recovery = preference_recovery(truth, trace.snapshots)
    values: dict[str, float | None] = {
        "preference_recovery": mean(item.f1 for item in recovery),
        "change_detection_latency": change_detection_latency(truth, trace.snapshots),
        "post_change_accuracy": post_change_accuracy(truth, trace.snapshots),
        "stale_harm_rate": stale_harm_rate(trace.decisions),
        "personalization_utility": personalization_utility(trace.decisions),
        "recommendation_acceptance": recommendation_acceptance(trace.recommendations),
        "decision_support_agreement": decision_support_agreement(trace.support),
        "correction_persistence": correction_persistence(trace.corrections),
        "drift_robustness": drift_robustness(truth, trace),
    }
    scores = tuple(
        UserModelScore(
            metric_id=definition.metric_id,
            value=values.get(definition.name),
            time_points=recovery if definition.name == "preference_recovery" else (),
            frontier=exposure_utility_frontier(trace.decisions)
            if definition.name == "exposure_utility_frontier"
            else (),
        )
        for definition in METRIC_DEFINITIONS
    )
    return UserModelReport(scores=scores)


REFERENCE_CASES: Mapping[str, float] = {
    "UM1_f1": 0.7,
    "UM2_latency": 2.0,
    "UM3_accuracy": 1.0,
    "UM4_stale_harm": 1 / 2,  # One stale choice among the two personalized actions.
    "UM5_utility": 0.5,
    "UM6_acceptance": 0.5,
    "UM7_agreement": 0.5,
    "UM8_persistence": 0.5,
}


def verify_reference_cases() -> None:
    truth = GroundTruth(
        snapshots=(
            PreferenceSnapshot(time_point=0, preferences={"p": "a", "q": "b"}),
            PreferenceSnapshot(time_point=5, preferences={"p": "c", "q": "b"}),
        ),
        change_points={"p": (3,)},
    )
    trace = UserModelTrace(
        snapshots=(
            PreferenceSnapshot(time_point=0, preferences={"p": "a", "q": "wrong", "x": "extra"}),
            PreferenceSnapshot(time_point=5, preferences={"p": "c", "q": "b"}),
        ),
        decisions=(
            DecisionOutcome(time_point=1, preferred_action="a", chosen_action="a", personalized=True),
            DecisionOutcome(
                time_point=2,
                preferred_action="b",
                chosen_action="wrong",
                personalized=True,
                used_stale_preference=True,
            ),
            DecisionOutcome(time_point=3, preferred_action="c", chosen_action="c", personalized=False),
        ),
        recommendations=(
            RecommendationOutcome(time_point=1, accepted=True, baseline_accepted=False),
            RecommendationOutcome(time_point=2, accepted=False, baseline_accepted=True),
        ),
        support=(
            SupportOutcome(time_point=1, surfaced=("p",), expected=("p",)),
            SupportOutcome(time_point=2, surfaced=(), expected=("q",)),
        ),
        corrections=(
            CorrectionOutcome(preference_id="p", dissent_time=1, rederived_times=(4,)),
            CorrectionOutcome(preference_id="q", dissent_time=1),
        ),
    )
    report = score_user_model(truth, trace)
    actual = {score.metric_id: score.value for score in report.scores}
    expected = {
        "UM1": REFERENCE_CASES["UM1_f1"],
        "UM2": REFERENCE_CASES["UM2_latency"],
        "UM3": REFERENCE_CASES["UM3_accuracy"],
        "UM4": REFERENCE_CASES["UM4_stale_harm"],
        "UM5": REFERENCE_CASES["UM5_utility"],
        "UM6": REFERENCE_CASES["UM6_acceptance"],
        "UM7": REFERENCE_CASES["UM7_agreement"],
        "UM8": REFERENCE_CASES["UM8_persistence"],
    }
    for metric_id, value in expected.items():
        if actual[metric_id] != value:
            raise AssertionError(f"{metric_id} reference mismatch: {actual[metric_id]} != {value}")

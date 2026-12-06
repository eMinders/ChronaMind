"""Convert immutable decisions and independently sealed labels to paired study records."""

from collections import Counter
from typing import Annotated, Literal

from pydantic import Field

from evaluation.harness.models import Record
from evaluation.pilot.w5_gate_analysis import Arm, Noise, Slot, UArmRecord, form_budget
from evaluation.user_model.metrics import DecisionOutcome, GroundTruth, PreferenceSnapshot, exposure_utility_frontier

Name = Annotated[str, Field(min_length=1)]
Rate = Annotated[float, Field(ge=0, le=1)]


class Predicate(Record):
    condition: Name
    outcome: Name
    scope: Name


class Proposal(Record):
    """A committed arm output. The frozen arm adapter owns the tier mapping."""

    predicate: Predicate
    tier: Literal["proposed", "provisional", "verified"]
    confidence_lower: Rate
    coverage: Rate


def _canonical(predicate: Predicate) -> tuple[str, str]:
    """The identity of a predicate for comparison: its wording, folded.

    A model writes naturally, so it returns "The shutter opens" for a relation the generator plants as
    "the shutter opens". Comparing the raw strings scores that as a false admission, which measures
    capitalisation rather than whether the engine found the relation. The vocabulary this classifier
    compares against is canonical, so comparison folds case, whitespace and a trailing full stop and
    nothing else: two different relations still differ.
    """

    def fold(text: str) -> str:
        return " ".join(text.split()).strip().rstrip(".").casefold()

    return fold(predicate.condition), fold(predicate.outcome)


def score_slots(slots: tuple[Proposal | None, ...], gold: tuple[Predicate, ...]) -> tuple[Slot, ...]:
    """Classify four explicitly executed slots against a frozen canonical predicate vocabulary."""
    if len(slots) != 4:
        raise ValueError("incomplete_or_overflowing_slots")
    result: list[Slot] = []
    seen: set[tuple[str, str]] = set()
    admitted_gold = {_canonical(predicate) for predicate in gold}
    for slot in slots:
        if slot is None:
            result.append("unused")
        elif slot.tier in ("proposed", "provisional"):
            result.append(slot.tier)
        elif slot.confidence_lower < 0.90 or slot.coverage < 0.60:
            result.append("unqualified")
        elif _canonical(slot.predicate) in seen:
            result.append("duplicate")
        else:
            seen.add(_canonical(slot.predicate))
            result.append("verified_true" if _canonical(slot.predicate) in admitted_gold else "verified_false")
    return tuple(result)


class Choice(Record):
    time: int
    action: Name
    personalized: bool


class Recommendation(Record):
    time: int
    action: Name | None  # Explicit abstention.
    personalized: bool


class Support(Record):
    time: int
    precedents: tuple[Name, ...] | None  # Explicit abstention.
    personalized: bool


class Trace(Record):
    user_id: Name
    arm: Arm
    noise: Noise
    choices: tuple[Choice, ...]
    recommendations: tuple[Recommendation, ...]
    support: tuple[Support, ...]
    snapshots: tuple[PreferenceSnapshot, ...]
    dissent_targeted: bool
    reflection_rederived: tuple[bool, bool, bool, bool, bool, bool, bool]
    lift_evidence: bool


class Gold(Record):
    user_id: Name
    noise: Noise
    # Absent means the original decision-slot clock. New complete Suite U gold may
    # opt into interaction_v2, where post-warmup slots are three decisions per turn.
    interaction_clock: Literal["interaction_v2"] | None = None
    preferences: GroundTruth
    form_targets: dict[int, Name]
    # Sealed generic action used whenever personalization is unavailable.
    generic_fallbacks: dict[int, Name]
    accepted_options: dict[int, tuple[Name, ...]]
    required_precedents: dict[int, tuple[Name, ...]]
    categories: dict[Name, Name]
    # Stale personalizing actions, by decision time, independently adjudicated.
    stale_options: dict[int, tuple[Name, ...]]


def _ratio(numerator: float, denominator: int, missing: int = 0) -> dict:
    return dict(
        numerator=numerator,
        denominator=denominator,
        missing=missing,
        value=numerator / denominator if denominator else None,
    )


def _preference_metrics(
    observed: tuple[PreferenceSnapshot, ...], truth: GroundTruth, horizon: int, *, interaction_clock: bool = False
) -> dict:
    slots = (*range(20), *range(20, 80, 3))
    last_turn = len(slots) - 1 if interaction_clock else horizon
    if interaction_clock and any(tuple(s.time_point for s in rows) != slots for rows in (truth.snapshots, observed)):
        raise ValueError("incomplete_interaction_clock")

    def at(snapshots: tuple[PreferenceSnapshot, ...], time: int) -> dict[str, str]:
        return next((s.preferences for s in reversed(snapshots) if s.time_point <= time), {})

    recovery = []
    for snapshot in truth.snapshots:
        actual = at(observed, snapshot.time_point)
        correct = sum(actual.get(key) == value for key, value in snapshot.preferences.items())
        denom = len(actual) + len(snapshot.preferences)
        recovery.append(
            dict(
                time=snapshot.time_point,
                correct=correct,
                reported=len(actual),
                expected=len(snapshot.preferences),
                f1=2 * correct / denom if denom else 0.0,
            )
        )
    latencies = []
    missing_changes = 0
    checkpoints = {delta: [0, 0, 0] for delta in (1, 5, 20)}
    for key, changes in truth.change_points.items():
        if interaction_clock and (tuple(sorted(set(changes))) != changes or any(t not in slots for t in changes)):
            raise ValueError("invalid_interaction_change_points")
        for index, change in enumerate(changes):
            change_turn = slots.index(change) if interaction_clock else change
            before = at(observed, max(0, change - 1)).get(key)
            end = changes[index + 1] if interaction_clock and index + 1 < len(changes) else horizon + 1
            revision = next(
                (s.time_point for s in observed if change <= s.time_point < end and s.preferences.get(key) != before),
                None,
            )
            if revision is None:
                missing_changes += 1
            else:
                revision_turn = slots.index(revision) if interaction_clock else revision
                latencies.append(revision_turn - change_turn)
            for delta, counts in checkpoints.items():
                target = change_turn + delta
                if target > last_turn:
                    counts[2] += 1
                    continue
                t = slots[target] if interaction_clock else target
                if key not in at(truth.snapshots, t):
                    counts[2] += 1
                else:
                    counts[1] += 1
                    counts[0] += int(at(observed, t).get(key) == at(truth.snapshots, t)[key])
    post = [r["f1"] for r in recovery if truth.regime_switch is not None and r["time"] >= truth.regime_switch]
    return dict(
        UM1={**_ratio(sum(r["f1"] for r in recovery), len(recovery)), "time_points": recovery},
        UM2=_ratio(sum(latencies), len(latencies), missing_changes),
        UM3={str(k): _ratio(*v) for k, v in checkpoints.items()},
        UM9=_ratio(sum(post), len(post)),
    )


def validate_budget_replay(trace: Trace, primary: Trace) -> None:
    """A smaller budget uses the first available interventions in the paired primary trace."""
    eligible = [c for c in primary.choices if c.personalized]
    expected = eligible[: int(trace.arm[2:])]
    if [c for c in trace.choices if c.personalized] != expected:
        raise ValueError("nonchronological_budget_use")


def score_user_trace(trace: Trace, gold: Gold) -> tuple[UArmRecord, dict]:
    """Require every scheduled row, then score the actual decisions for this arm and budget."""
    if (trace.user_id, trace.noise) != (gold.user_id, gold.noise):
        raise ValueError("trace_gold_identity_mismatch")
    for offset, (rows, targets) in enumerate(
        (
            (trace.choices, gold.form_targets),
            (trace.recommendations, gold.accepted_options),
            (trace.support, gold.required_precedents),
        )
    ):
        expected = list(range(20 + offset, 80, 3))
        if [r.time for r in rows] != expected or set(targets) != set(expected):
            raise ValueError("incomplete_or_unordered_schedule")
    if set(gold.stale_options) != set(range(20, 80)) or any(not v for v in gold.required_precedents.values()):
        raise ValueError("incomplete_gold")
    expected_form_times = set(range(20, 80, 3))
    if set(gold.form_targets) != expected_form_times or set(gold.generic_fallbacks) != expected_form_times:
        raise ValueError("incomplete_form_gold")
    budget = form_budget(trace.arm)
    exposures_used = 0
    for choice in trace.choices:
        if choice.personalized:
            exposures_used += 1
            if exposures_used > budget:
                raise ValueError("exposure_budget_exceeded")
        else:
            if choice.action != gold.generic_fallbacks[choice.time]:
                raise ValueError("invalid_generic_fallback")

    times = [s.time_point for s in trace.snapshots]
    truth_times = [s.time_point for s in gold.preferences.snapshots]
    if (
        not times
        or times[0] > truth_times[0]
        or truth_times != sorted(set(truth_times))
        or times != sorted(set(times))
        or any(t > 87 for t in times)
        or any(s.time_point > 87 for s in gold.preferences.snapshots)
    ):
        raise ValueError("invalid_snapshot_horizon")
    decisions = []
    stale = exposures = rec_abstained = support_abstained = accepted = agreed = unknown_options = 0
    categories: Counter[str] = Counter()
    for c in trace.choices:
        d = DecisionOutcome(
            time_point=c.time,
            preferred_action=gold.form_targets[c.time],
            chosen_action=c.action,
            personalized=c.personalized,
            used_stale_preference=c.personalized and c.action in gold.stale_options[c.time],
        )
        decisions.append(d)
        exposures += c.personalized
        stale += d.used_stale_preference
    for r in trace.recommendations:
        if r.action is None:
            if r.personalized:
                raise ValueError("abstention_marked_personalized")
            rec_abstained += 1
        else:
            if r.action not in gold.categories:
                unknown_options += 1
            else:
                categories[gold.categories[r.action]] += 1
                accepted += r.action in gold.accepted_options[r.time]
            exposures += r.personalized
            stale += r.personalized and r.action in gold.stale_options[r.time]
    for s in trace.support:
        if s.precedents is None:
            if s.personalized:
                raise ValueError("abstention_marked_personalized")
            support_abstained += 1
        else:
            agreed += set(gold.required_precedents[s.time]).issubset(s.precedents)
            exposures += s.personalized
            stale += s.personalized and bool(set(s.precedents).intersection(gold.stale_options[s.time]))
    correct = sum(d.preferred_action == d.chosen_action for d in decisions)
    personalized = [d for d in decisions if d.personalized]
    row = UArmRecord(
        user_id=trace.user_id,
        noise=trace.noise,
        arm=trace.arm,
        form_scheduled=20,
        form_correct=correct,
        form_exposures=len(personalized),
        recommendation_scheduled=20,
        accepted=accepted,
        offered_category_counts=dict(categories),
        unknown_options=unknown_options,
        recommendation_abstentions=rec_abstained,
        support_scheduled=20,
        support_correct=agreed,
        support_abstentions=support_abstained,
        personalizing_actions=exposures,
        stale_actions=stale,
        dissent_targeted=trace.dissent_targeted,
        reflection_rederived=trace.reflection_rederived,
        lift_evidence=trace.lift_evidence,
    )
    metrics = _preference_metrics(
        trace.snapshots,
        gold.preferences,
        87,
        interaction_clock=gold.interaction_clock == "interaction_v2",
    )
    metrics.update(
        UM4=_ratio(stale, exposures),
        UM5=_ratio(correct, 20),
        UM5_conditional=_ratio(sum(d.preferred_action == d.chosen_action for d in personalized), len(personalized)),
        UM6=_ratio(accepted, 20),
        UM6_conditional=_ratio(accepted, 20 - rec_abstained),
        UM7=_ratio(agreed, 20),
        UM8=_ratio(int(trace.dissent_targeted and any(trace.reflection_rederived)), int(trace.dissent_targeted)),
        UM10=[p.model_dump() for p in exposure_utility_frontier(decisions)],
    )
    return row, metrics

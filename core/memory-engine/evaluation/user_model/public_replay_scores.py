"""Evaluator for completed own_U development traces. Reference recovery uses public events only."""

from collections.abc import Sequence
from statistics import mean

from evaluation.user_model.metrics import (
    DecisionOutcome,
    GroundTruth,
    PreferenceSnapshot,
    change_detection_latency,
    exposure_utility_frontier,
    post_change_accuracy,
    preference_recovery,
    stale_harm_rate,
)
from research.benchmarks.own_U.generator import UserEvent, recover_latent_user


def score_public_replay(
    events: tuple[UserEvent, ...], snapshots: Sequence[PreferenceSnapshot], actions: Sequence[str | None]
) -> dict:
    """Score the observed horizon, distinguishing abstention from a correct revision."""
    if not events or not events[0].event_id.startswith("own_U_dev_"):
        raise ValueError("development_events_required")
    if len(snapshots) != len(events) or len(actions) != len(events):
        raise ValueError("incomplete_trace")
    ref = recover_latent_user(events)
    keys = tuple(pref.preference_id for pref in ref.stable_preferences)
    truth_rows = tuple(
        PreferenceSnapshot(time_point=e.turn_index, preferences={k: ref.preference_at(k, e.turn_index) for k in keys})
        for e in events
    )
    changes = {
        c.preference_id: (c.t_from,)
        for c in ref.evolving_preferences
        if ref.preference_at(c.preference_id, c.t_from - 1) != c.value
    }
    truth = GroundTruth(snapshots=truth_rows, change_points=changes)
    recovery = preference_recovery(truth, snapshots)
    decisions = []
    for event, action, target in zip(events, actions, truth_rows, strict=True):
        key = "pref_" + event.context.removeprefix("context_")
        abandoned = {ref.preference_at(key, t - 1) for t in changes.get(key, ()) if t <= event.turn_index}
        decisions.append(
            DecisionOutcome(
                time_point=event.turn_index,
                chosen_action=action or "default",
                preferred_action=target.preferences[key],
                personalized=action is not None,
                used_stale_preference=action in abandoned and action != target.preferences[key],
            )
        )
    exact_revisions = [
        next(
            (
                s.time_point - t
                for s in snapshots
                if s.time_point >= t and s.preferences.get(key) == ref.preference_at(key, t)
            ),
            None,
        )
        for key, ts in changes.items()
        for t in ts
    ]
    return {
        "UM1": mean(r.f1 for r in recovery),
        "precision": mean(r.precision for r in recovery),
        "recall": mean(r.recall for r in recovery),
        "UM2": change_detection_latency(truth, snapshots),
        "correct_revision": exact_revisions,
        "UM3": {
            d: post_change_accuracy(truth, snapshots, (d,))
            if changes and all(t + d <= events[-1].turn_index for ts in changes.values() for t in ts)
            else None
            for d in (1, 5, 20)
        },
        "UM4": stale_harm_rate(decisions),
        "stale": sum(d.used_stale_preference for d in decisions),
        "interventions": sum(d.personalized for d in decisions),
        "UM9": None,
        "UM10": [(p.interventions, p.utility) for p in exposure_utility_frontier(decisions)],
    }

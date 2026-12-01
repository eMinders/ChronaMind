"""Reproduce UM-010 development diagnostics with ``python -m evaluation.user_model.facet_development``.

Synthetic 40-turn scenarios use the public own_U context/action representation. The
operator sees only completed observations. A separate evaluator supplies the desired
choice, change time, and noise label once predictions have been collected.
"""

import json
from collections.abc import Sequence
from typing import Literal

from pydantic import Field

from chronamind_cognition.facets import propose_facet
from custom_memory_engine.api.facet_predicate import Observation, choice_observation
from evaluation.harness.models import Record
from evaluation.user_model.metrics import (
    DecisionOutcome,
    GroundTruth,
    PreferenceSnapshot,
    UserModelScore,
    UserModelTrace,
    personalization_utility,
    post_change_accuracy,
    score_user_model,
    stale_harm_rate,
)

type Level = Literal["consistent", "inconsistent", "evolving"]
_SCOPE = "/u/development/"
_SLOT = "context_0"


class PublicChoice(Record):
    event_id: str = Field(min_length=1)
    turn_index: int = Field(ge=0)
    context: str
    action: str


class DevelopmentReport(Record):
    evidence: Literal["synthetic_development"] = "synthetic_development"
    noise_level: Level
    scores: tuple[UserModelScore, ...]
    post_change_by_delta: dict[int, float]
    post_switch_utility: float | None


def replay_choices(events: Sequence[PublicChoice]) -> tuple[PreferenceSnapshot, ...]:
    """Update after each public event. Each index names the final state of that turn."""
    opportunities: dict[str, list[Observation]] = {}
    predictions: dict[str, str] = {}
    snapshots: list[PreferenceSnapshot] = []
    seen: set[str] = set()
    previous_turn = -1
    for event in events:
        if event.turn_index <= previous_turn or event.event_id in seen:
            raise ValueError("unique_chronological_events_required")
        previous_turn = event.turn_index
        seen.add(event.event_id)
        observation = choice_observation(event.event_id, _SCOPE, event.context, event.action)
        if observation is not None:
            window = opportunities.setdefault(event.context, [])
            window.append(observation)
            del window[:-5]
            proposal = propose_facet(window, scope=_SCOPE, slot=event.context)
            key = f"pref_{event.context[-1]}"
            if proposal is None:
                predictions.pop(key, None)
            else:
                predictions[key] = proposal.predicate.value
        snapshots.append(PreferenceSnapshot(time_point=event.turn_index, preferences=predictions.copy()))
    return tuple(snapshots)


def synthetic_development(level: Level) -> DevelopmentReport:
    """Score pre-action choices and post-observation recovery at each turn."""
    if level not in ("consistent", "inconsistent", "evolving"):
        raise ValueError("unknown_noise_level")
    switch = 12 if level == "evolving" else None
    target = tuple("teal" if switch is not None and turn >= switch else "blue" for turn in range(40))
    events = tuple(
        PublicChoice(
            event_id=f"s-{turn}",
            turn_index=turn,
            context=_SLOT,
            action="action_noise" if level == "inconsistent" and turn % 10 == 3 else f"action_0_{value}",
        )
        for turn, value in enumerate(target)
    )
    observed = replay_choices(events)
    truth = GroundTruth(
        snapshots=tuple(PreferenceSnapshot(time_point=t, preferences={"pref_0": v}) for t, v in enumerate(target)),
        change_points={} if switch is None else {"pref_0": (switch,)},
        regime_switch=switch,
    )
    decisions: list[DecisionOutcome] = []
    for turn, expected in enumerate(target):
        prediction = observed[turn - 1].preferences.get("pref_0") if turn else None
        decisions.append(
            DecisionOutcome(
                time_point=turn,
                preferred_action=expected,
                chosen_action=prediction or "default",
                personalized=prediction is not None,
                used_stale_preference=(switch is not None and turn >= switch and prediction == "blue"),
            )
        )
    trace = UserModelTrace(snapshots=observed, decisions=tuple(decisions))
    scores = []
    for score in score_user_model(truth, trace).scores:
        if score.metric_id not in ("UM1", "UM2", "UM3", "UM4", "UM9", "UM10"):
            continue
        if score.metric_id == "UM4":
            # The denominator in USER_MODEL §5.2 is personalized actions only.
            score = score.model_copy(update={"value": stale_harm_rate([d for d in decisions if d.personalized])})
        if switch is None and score.metric_id in ("UM3", "UM9"):
            score = score.model_copy(update={"value": None})
        scores.append(score)
    return DevelopmentReport(
        noise_level=level,
        scores=tuple(scores),
        post_change_by_delta={}
        if switch is None
        else {delta: post_change_accuracy(truth, observed, (delta,)) for delta in (1, 5, 20)},
        post_switch_utility=None if switch is None else personalization_utility(decisions[switch:]),
    )


if __name__ == "__main__":
    print(
        json.dumps(
            [
                synthetic_development(level).model_dump(mode="json")
                for level in ("consistent", "inconsistent", "evolving")
            ],
            sort_keys=True,
        )
    )

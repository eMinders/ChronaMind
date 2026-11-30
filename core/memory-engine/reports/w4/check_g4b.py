"""Development-only evidence checks supplementing the W4 instrument tests."""

import re

from evaluation.harness.models import IngestEvent
from evaluation.user_model.metrics import (
    DecisionOutcome,
    GroundTruth,
    PreferenceSnapshot,
    UserModelTrace,
    score_user_model,
)
from research.benchmarks.own_P.generator import ROUTES, Context, Observation, generate_suite_p, recover_rule
from research.benchmarks.own_U.generator import generate_suite_u, oracle_recover, verify_suite_u
from research.benchmarks.renderings import render_dev_p


def public_word(content: str, choices: dict[str, str]) -> str:
    (word,) = [value for token, value in choices.items() if re.search(rf"\b{token}\b", content)]
    return word


def check_register_rules() -> None:
    source = generate_suite_p()
    gold = {s.scenario_id: s.rule for s in source.scenarios}
    variants = render_dev_p(source.scenarios)
    for variant in variants:
        observations = []
        for event in variant.case.events:
            if isinstance(event, IngestEvent):
                content = event.turn.content
                weather = public_word(content, {"جافة": "dry", "ممـطرة": "rainy", "dry": "dry", "rainy": "rainy"})
                shift = public_word(content, {"صباحية": "early", "مسائية": "late", "early": "early", "late": "late"})
                observations.append(
                    Observation(
                        turn_id=event.turn.turn_id,
                        context=Context(weather=weather, shift=shift),
                        route=public_word(content, {route: route for route in ROUTES}),
                    )
                )
        assert recover_rule(tuple(observations)) == gold[variant.scenario_id]
    print(f"own_P register rules recovered: {len(variants)}/{len(variants)}")


def check_oracle_control() -> None:
    suite = generate_suite_u("dev")
    verify_suite_u(suite)
    for scenario in suite.scenarios:
        # Identical public events must produce the same solved answer even when the sealed envelope is altered.
        original = scenario.latent_user
        changed = original.model_copy(
            update={"goals": original.goals[::-1], "constraints": original.constraints[::-1], "change_points": (11,)}
        )
        alternative = scenario.model_copy(update={"latent_user": changed})
        assert alternative.public_events() == scenario.public_events()
        recovered = oracle_recover(scenario)
        assert recovered == original and oracle_recover(alternative) == recovered
    print(f"own_U public-event oracle recovery: {len(suite.scenarios)}/{len(suite.scenarios)}")


def check_additional_hand_references() -> None:
    snapshots = tuple(PreferenceSnapshot(time_point=t, preferences={"p": v}) for t, v in enumerate("abb"))
    trace = UserModelTrace(
        snapshots=(snapshots[0], snapshots[2]),
        decisions=(
            DecisionOutcome(time_point=1, preferred_action="a", chosen_action="a", personalized=True),
            DecisionOutcome(time_point=2, preferred_action="b", chosen_action="a"),
        ),
    )
    scores = {
        s.metric_id: s for s in score_user_model(GroundTruth(snapshots=snapshots, regime_switch=1), trace).scores
    }
    assert scores["UM9"].value == 0.5
    assert [(point.interventions, point.utility) for point in scores["UM10"].frontier] == [(0, 0), (1, 1), (1, 0.5)]
    print("UM9 and UM10 additional references matched")


if __name__ == "__main__":
    check_register_rules()
    check_oracle_control()
    check_additional_hand_references()

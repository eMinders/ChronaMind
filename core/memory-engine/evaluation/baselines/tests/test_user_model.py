"""UM-002 hand references and UM-003 baseline failure signatures."""

from evaluation.user_model.baselines import run_baseline
from evaluation.user_model.metrics import (
    GroundTruth,
    PreferenceSnapshot,
    UserModelTrace,
    score_user_model,
    verify_reference_cases,
)
from research.benchmarks.own_U.generator import generate_suite_u


def test_user_model_hand_computed_references() -> None:
    verify_reference_cases()


def test_all_metric_ids_are_present_once() -> None:
    truth = GroundTruth(snapshots=(PreferenceSnapshot(time_point=0, preferences={"p": "a"}),))
    report = score_user_model(truth, UserModelTrace())
    assert tuple(score.metric_id for score in report.scores) == tuple(f"UM{index}" for index in range(1, 11))


def test_static_and_frozen_fail_change_dimensions() -> None:
    scenario = generate_suite_u("dev", seed=17, scenario_count=3).scenarios[2]
    truth = GroundTruth(
        snapshots=(
            PreferenceSnapshot(time_point=0, preferences={"pref_0": scenario.latent_user.preference_at("pref_0", 0)}),
            PreferenceSnapshot(
                time_point=10, preferences={"pref_0": scenario.latent_user.preference_at("pref_0", 10)}
            ),
            PreferenceSnapshot(
                time_point=23, preferences={"pref_0": scenario.latent_user.preference_at("pref_0", 23)}
            ),
        ),
        change_points={"pref_0": (10,)},
    )
    for baseline_name in ("X-static", "X-frozen"):
        run = run_baseline(baseline_name, scenario.public_events())
        trace = UserModelTrace(
            snapshots=tuple(
                PreferenceSnapshot(
                    time_point=snapshot.time_point,
                    preferences={item.preference_id: item.value for item in snapshot.predictions},
                )
                for snapshot in run.snapshots
            )
        )
        scores = {score.metric_id: score.value for score in score_user_model(truth, trace).scores}
        assert scores["UM2"] is None
        assert scores["UM3"] == 0.0


def test_baselines_are_provider_free_and_costed_as_local_operations() -> None:
    scenario = generate_suite_u("dev", seed=17, scenario_count=1).scenarios[0]
    for name in ("X-nomodel", "X-static", "X-asserted-only", "X-frozen"):
        run = run_baseline(name, scenario.public_events())
        assert run.usage.tokens == 0
        assert run.usage.cost_usd == 0

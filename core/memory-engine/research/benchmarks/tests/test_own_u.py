"""Focused UM-001 checks for deterministic generation and oracle boundaries."""

from research.benchmarks.own_U.generator import (
    generate_suite_u,
    oracle_recover,
    verify_suite_u,
)


def test_own_u_generation_is_deterministic_and_temporally_ordered() -> None:
    first = generate_suite_u("dev", seed=17, scenario_count=6)
    second = generate_suite_u("dev", seed=17, scenario_count=6)

    assert first == second
    verify_suite_u(first)
    assert first.noise_counts == {"consistent": 2, "inconsistent": 2, "evolving": 2}
    assert all(
        event.occurred_at < next_event.occurred_at
        for scenario in first.scenarios
        for event, next_event in zip(scenario.events, scenario.events[1:], strict=False)
    )


def test_own_u_contains_stable_evolving_policy_and_oracle_recovery() -> None:
    dataset = generate_suite_u("test", seed=23, scenario_count=3)
    scenario = dataset.scenarios[2]
    latent = oracle_recover(scenario)

    assert latent.stable_preferences
    assert latent.evolving_preferences
    assert latent.goals
    assert latent.constraints
    assert latent.decision_policy
    assert latent.change_points == (10,)
    assert any(item.is_change_point for item in scenario.oracle_events)
    assert scenario.public_events() == scenario.events
    assert all("latent_user" not in event.model_dump_json() for event in scenario.public_events())


def test_own_u_noise_levels_preserve_the_same_latent_shape() -> None:
    dataset = generate_suite_u("dev", seed=91, scenario_count=3)
    shapes = [
        (
            tuple(item.preference_id for item in scenario.latent_user.stable_preferences),
            tuple(item.preference_id for item in scenario.latent_user.evolving_preferences),
            scenario.latent_user.change_points,
        )
        for scenario in dataset.scenarios
    ]

    assert all(shape[1] == ("pref_0",) and shape[2] == (10,) for shape in shapes)
    assert {scenario.noise_level for scenario in dataset.scenarios} == {"consistent", "inconsistent", "evolving"}

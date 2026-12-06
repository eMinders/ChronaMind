"""Invented predictions and separately constructed labels for the paired scorer."""

import pytest

from evaluation.pilot.semantic_adapters import (
    Choice,
    Gold,
    Predicate,
    Proposal,
    Recommendation,
    Support,
    Trace,
    score_slots,
    score_user_trace,
    validate_budget_replay,
)
from evaluation.user_model.metrics import GroundTruth, PreferenceSnapshot


def test_only_qualified_distinct_exact_predicates_enter_precision() -> None:
    target = Predicate(condition="morning", outcome="tea", scope="home")
    good = Proposal(predicate=target, tier="verified", confidence_lower=0.90, coverage=0.60)
    wrong = good.model_copy(update={"predicate": target.model_copy(update={"outcome": "coffee"})})
    low = good.model_copy(update={"confidence_lower": 0.89})
    assert score_slots((low, good, wrong, good), (target,)) == (
        "unqualified",
        "verified_true",
        "verified_false",
        "duplicate",
    )
    assert score_slots((None,) * 4, ()) == ("unused",) * 4
    with pytest.raises(ValueError, match="incomplete"):
        score_slots((good,), ())


def study() -> tuple[Trace, Gold]:
    snapshots = (
        PreferenceSnapshot(time_point=0, preferences={"drink": "water"}),
        PreferenceSnapshot(time_point=74, preferences={"drink": "tea"}),
    )
    trace = Trace(
        user_id="invented",
        noise="change",
        arm="P-5",
        choices=tuple(
            Choice(time=t, action="tea" if i < 5 else "water", personalized=i < 5)
            for i, t in enumerate(range(20, 80, 3))
        ),
        recommendations=tuple(
            Recommendation(time=t, action=None if i == 0 else "tea", personalized=i != 0)
            for i, t in enumerate(range(21, 80, 3))
        ),
        support=tuple(
            Support(time=t, precedents=None if i == 0 else ("prior",), personalized=i != 0)
            for i, t in enumerate(range(22, 80, 3))
        ),
        snapshots=snapshots,
        dissent_targeted=True,
        reflection_rederived=(False, False, False, False, False, False, False),
        lift_evidence=False,
    )
    gold = Gold(
        user_id=trace.user_id,
        noise=trace.noise,
        preferences=GroundTruth(snapshots=snapshots, change_points={"drink": (74,)}),
        form_targets={r.time: "tea" for r in trace.choices},
        generic_fallbacks={r.time: "water" for r in trace.choices},
        accepted_options={r.time: ("tea",) for r in trace.recommendations},
        required_precedents={r.time: ("prior",) for r in trace.support},
        categories={"tea": "beverages"},
        stale_options={t: ("prior", "tea") if t in (24, 25) else () for t in range(20, 80)},
    )
    return trace, gold


def test_all_three_tasks_contribute_to_exposure_and_scheduled_denominators() -> None:
    trace, gold = study()
    row, m = score_user_trace(trace, gold)
    assert (row.form_correct, row.form_exposures, row.personalizing_actions, row.stale_actions) == (5, 5, 43, 2)
    assert m["UM5"]["value"] == 0.25 and m["UM5_conditional"]["value"] == 1
    assert (m["UM6"]["value"], m["UM6_conditional"]["value"], m["UM7"]["value"]) == (0.95, 1, 0.95)
    assert m["UM8"]["value"] == 0 and m["UM9"]["value"] is None
    assert m["UM3"]["20"] == dict(numerator=0, denominator=0, missing=1, value=None)
    assert m["UM1"]["value"] == 1 and m["UM2"]["value"] == 0
    assert m["UM10"][-1] == dict(interventions=5, utility=0.25)
    assert row.offered_category_counts == {"beverages": 19}


@pytest.mark.parametrize(
    ("changes", "revisions", "latency", "checkpoints"),
    [
        # +20 lands exactly on the final snapshot. The recovery crosses the warmup boundary.
        ((19,), (22,), (3, 1, 0), ((0, 1, 0), (1, 1, 0), (1, 1, 0))),
        # A single post-warmup interaction spans three decision slots.
        ((20,), (21,), (1, 1, 0), ((1, 1, 0), (1, 1, 0), (0, 0, 1))),
        # A revision at the adjacent change belongs to that change. Compare UM3 with current truth.
        ((20, 21), (21,), (0, 1, 1), ((0, 2, 0), (0, 2, 0), (0, 0, 2))),
        # Last visible change with no revision and no remaining interaction checkpoints.
        ((39,), (), (0, 0, 1), ((0, 0, 1), (0, 0, 1), (0, 0, 1))),
    ],
)
def test_complete_interaction_clock(changes, revisions, latency, checkpoints) -> None:
    trace, gold = study()
    slots = (*range(20), *range(20, 80, 3))

    def snapshots(switches):
        return tuple(
            PreferenceSnapshot(
                time_point=slot, preferences={"drink": ("water", "tea")[sum(s <= t for s in switches) % 2]}
            )
            for t, slot in enumerate(slots)
        )

    truth = GroundTruth(snapshots=snapshots(changes), change_points={"drink": tuple(slots[t] for t in changes)})
    trace = trace.model_copy(update={"snapshots": snapshots(revisions)})
    gold = gold.model_copy(update={"interaction_clock": "interaction_v2", "preferences": truth})
    _, metrics = score_user_trace(trace, gold)
    for result, expected in zip((metrics["UM2"], *metrics["UM3"].values()), (latency, *checkpoints), strict=True):
        assert (result["numerator"], result["denominator"], result["missing"]) == expected


def test_interaction_clock_refuses_change_at_a_recommendation_slot() -> None:
    trace, gold = study()
    snapshots = tuple(
        PreferenceSnapshot(time_point=t, preferences={"drink": "water"}) for t in (*range(20), *range(20, 80, 3))
    )
    truth = GroundTruth(snapshots=snapshots, change_points={"drink": (21,)})
    with pytest.raises(ValueError, match="invalid_interaction_change_points"):
        score_user_trace(
            trace.model_copy(update={"snapshots": snapshots}),
            gold.model_copy(update={"interaction_clock": "interaction_v2", "preferences": truth}),
        )


def test_clock_version_controls_sparse_input_and_horizon() -> None:
    trace, gold = study()
    # Old sealed inputs omitted the version. Slot 79 (+5) was in the legacy horizon of 87.
    legacy = Gold.model_validate_json(gold.model_dump_json(exclude={"interaction_clock"}))
    _, metrics = score_user_trace(trace, legacy)
    assert metrics["UM3"]["5"] == dict(numerator=1, denominator=1, missing=0, value=1)
    with pytest.raises(ValueError, match="incomplete_interaction_clock"):
        score_user_trace(trace, legacy.model_copy(update={"interaction_clock": "interaction_v2"}))


def test_fallbacks_and_budget_must_be_frozen_and_chronological() -> None:
    trace, gold = study()
    late_personalization = trace.model_copy(
        update={
            "choices": tuple(
                choice.model_copy(
                    update={"action": "tea" if choice.time == 35 else "water", "personalized": choice.time == 35}
                )
                for choice in trace.choices
            )
        }
    )
    with pytest.raises(ValueError, match="nonchronological"):
        validate_budget_replay(late_personalization, trace.model_copy(update={"arm": "P-10"}))
    validate_budget_replay(late_personalization, late_personalization.model_copy(update={"arm": "P-10"}))

    over_budget = trace.model_copy(
        update={"choices": tuple(choice.model_copy(update={"personalized": True}) for choice in trace.choices)}
    )
    with pytest.raises(ValueError, match="exposure_budget"):
        score_user_trace(over_budget, gold)

    with pytest.raises(ValueError, match="generic_fallback"):
        score_user_trace(
            trace.model_copy(
                update={
                    "choices": (
                        trace.choices[0],
                        *trace.choices[1:-1],
                        trace.choices[-1].model_copy(update={"action": "tea", "personalized": False}),
                    )
                }
            ),
            gold,
        )


def test_unknown_recommendation_is_zero_scoring_and_not_a_category() -> None:
    trace, gold = study()
    recommendations = tuple(
        recommendation.model_copy(update={"action": "unlisted"}) if recommendation.action == "tea" else recommendation
        for recommendation in trace.recommendations
    )
    row, metrics = score_user_trace(trace.model_copy(update={"recommendations": recommendations}), gold)
    assert row.unknown_options == 19
    assert row.offered_category_counts == {}
    assert metrics["UM6"]["value"] == 0


def test_missing_execution_or_incomplete_sealed_rubric_blocks_scoring() -> None:
    trace, gold = study()
    with pytest.raises(ValueError, match="schedule"):
        score_user_trace(trace.model_copy(update={"recommendations": trace.recommendations[1:]}), gold)
    with pytest.raises(ValueError, match="incomplete_gold"):
        score_user_trace(trace, gold.model_copy(update={"stale_options": {}}))
    with pytest.raises(ValueError, match="identity"):
        score_user_trace(trace, gold.model_copy(update={"user_id": "other"}))
    with pytest.raises(ValueError, match="snapshot_horizon"):
        score_user_trace(trace.model_copy(update={"snapshots": ()}), gold)


@pytest.mark.parametrize("exposures", [10, 11])
def test_no_sticky_control_uses_primary_arm_budget(exposures: int) -> None:
    trace, gold = study()
    choices = tuple(c.model_copy(update={"personalized": i < exposures}) for i, c in enumerate(trace.choices))
    control = trace.model_copy(update={"arm": "X-nosticky", "choices": choices})
    if exposures == 10:
        row, _ = score_user_trace(control, gold)
        assert row.form_exposures == 10
    else:
        with pytest.raises(ValueError, match="exposure_budget_exceeded"):
            score_user_trace(control, gold)

"""Synthetic longitudinal diagnostics for the public own_U event projection."""

import pytest
from pydantic import ValidationError

from evaluation.user_model.facet_development import PublicChoice, replay_choices, synthetic_development


def test_development_scores_are_stable_separate_by_regime_and_use_pre_action_predictions() -> None:
    for level in ("consistent", "inconsistent", "evolving"):
        report = synthetic_development(level)
        assert report == synthetic_development(level)
        assert report.noise_level == level
        scores = {score.metric_id: score for score in report.scores}
        assert tuple(scores) == ("UM1", "UM2", "UM3", "UM4", "UM9", "UM10")
        assert scores["UM1"].time_points[0].recall == 0
        assert scores["UM1"].time_points[-1].recall == 1
        assert scores["UM10"].frontier[-1].interventions == 38
        if level == "evolving":
            assert scores["UM2"].value == 2
            assert report.post_change_by_delta == {1: 0, 5: 1, 20: 1}
            assert scores["UM4"].value == 3 / 38
            assert scores["UM9"].value == 26 / 28
            assert report.post_switch_utility == 25 / 28
        else:
            assert scores["UM2"].value is None and scores["UM9"].value is None
            assert scores["UM4"].value == 0


def test_public_replay_refuses_label_bearing_envelopes_and_out_of_order_observations() -> None:
    args = dict(event_id="e", turn_index=0, context="context_0", action="action_0_blue")
    with pytest.raises(ValidationError):
        PublicChoice.model_validate({**args, "expected_action": "action_0_blue"})
    event = PublicChoice.model_validate(args)
    with pytest.raises(ValueError, match="chronological"):
        replay_choices((event, event))
    snapshots = replay_choices((event, event.model_copy(update={"event_id": "e2", "turn_index": 1})))
    assert [s.preferences for s in snapshots] == [{}, {"pref_0": "blue"}]

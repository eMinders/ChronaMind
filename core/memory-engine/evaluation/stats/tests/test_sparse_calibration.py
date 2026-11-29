"""Focused SD-009 calibration controls."""

from datetime import date

import pytest

from evaluation.stats.sparse_calibration import SparseObservation, calibrate_sparse_user
from evaluation.suites.sparse_user_calibration import dev_history, dev_observations, run_sparse_calibration


def test_three_to_seven_behavioural_observations_are_provisional_and_report_precision() -> None:
    for count in (3, 5, 7):
        result = calibrate_sparse_user(dev_observations(count), dev_history())
        assert result.tier == "provisional"
        assert result.evidence_kind == "latent_process"
        assert result.cp_bound_required
        assert 0.0 <= result.provisional_precision <= 1.0


def test_ten_behavioural_observations_can_be_verified_only_through_cp_gate() -> None:
    result = calibrate_sparse_user(dev_observations(10), dev_history())
    assert result.tier == "verified"
    assert result.cp_bound_required and result.cp_bound_passed
    assert result.confidence_lower >= result.tau_confidence
    assert result.coverage >= result.tau_coverage
    assert result.tau_confidence == 0.90
    assert result.tau_coverage == 0.60


def test_assert_written_single_value_is_self_evidence_and_is_not_latent_sampling() -> None:
    result = calibrate_sparse_user(dev_observations(3, stated=True), dev_history())
    assert result.tier == "verified"
    assert result.evidence_kind == "stated_preference"
    assert not result.cp_bound_required
    assert result.confidence_lower == 1.0
    assert result.provisional_precision == 1.0


def test_stated_fast_path_requires_assert_written_provenance() -> None:
    with pytest.raises(ValueError, match="stated_preference_requires_assert_write"):
        SparseObservation(
            profile="dev",
            facet="preference",
            user="u",
            day=date(2026, 1, 1),
            support=1,
            counter=0,
            undetermined=0,
            stated_single_valued=True,
        )


def test_report_proves_frozen_window_thresholds_and_tiers() -> None:
    report = run_sparse_calibration()
    assert report.window_days == 90
    assert report.dissent_cycles == 7
    assert report.verified_retains_thresholds
    assert report.provisional_precision_reported
    assert report.stated_fast_path_is_self_evidence
    assert tuple(item.observations for item in report.calibrations) == (3, 5, 7, 10, 3)

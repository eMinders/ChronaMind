"""Controls for the C-016 development-only quality instrument."""

import json

import pytest
from pydantic import ValidationError

from evaluation.judge.statement_calibration import DATA, DevCalibration, load_dev, report


def test_frozen_report_and_hand_counted_agreement() -> None:
    result = report(load_dev())
    assert result == json.loads((DATA / "agreement.json").read_bytes())
    assert result["lexical_vs_authored"] == {
        "sample_size": 16,
        "true_positive": 6,
        "false_negative": 2,
        "false_positive": 4,
        "true_negative": 4,
        "accuracy": 10 / 16,
        "kappa": 0.25,
    }
    assert result["inter_human"] is None


@pytest.mark.parametrize("split", ["train", "test"])
def test_other_splits_refused(split: str) -> None:
    payload = json.loads((DATA / "dev.json").read_bytes())
    payload["split"] = split
    with pytest.raises(ValidationError, match="split"):
        DevCalibration.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize("level", ["scenarios", "items"])
def test_ambiguous_ids_refused(level: str) -> None:
    payload = json.loads((DATA / "dev.json").read_bytes())
    rows = payload["scenarios"] if level == "scenarios" else payload["scenarios"][0]["items"]
    rows.append(rows[0])
    with pytest.raises(ValidationError, match="duplicate"):
        DevCalibration.model_validate_json(json.dumps(payload))


def test_rationale_edit_changes_manifest_even_with_same_scores() -> None:
    payload = json.loads((DATA / "dev.json").read_bytes())
    payload["scenarios"][0]["items"][0]["reason"] += " Revised."
    original = report(load_dev())
    edited = report(DevCalibration.model_validate_json(json.dumps(payload)))
    assert original["manifest"] != edited["manifest"]
    assert original["lexical_vs_authored"] == edited["lexical_vs_authored"]

"""Denied test attempts must fail before accessing split contents or output paths."""

import json
from pathlib import Path

import pytest

from evaluation.harness.config import HarnessConfig
from evaluation.harness.dummy import DummyAdapter, dummy_score
from evaluation.harness.guard import authorize_run
from evaluation.harness.models import SuiteId
from evaluation.harness.runner import run_evaluation
from evaluation.harness.tests.test_config_contract import config_data


@pytest.mark.parametrize("suite", ["P", "U"])
def test_single_configuration_runner_cannot_consume_a_paired_study(tmp_path: Path, suite: SuiteId) -> None:
    with pytest.raises(ValueError, match=f"own_{suite.lower()}_requires_paired_confirmatory_runner"):
        run_evaluation(
            config=HarnessConfig.model_validate_json(json.dumps(config_data())),
            suite_id=suite,
            split="test",
            split_path=tmp_path / "unopened",
            case_loader=lambda: pytest.fail("opened held-out cases"),
            adapter_factory=DummyAdapter,
            scorer=dummy_score,
            run_id="synthetic",
            output_root=tmp_path,
            repo_root=tmp_path,
            confirm_one_shot_test_run=True,
            pilot_freeze_path=tmp_path / "absent",
        )
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("confirm", [False, True])
def test_missing_freeze_denies_before_split_access(tmp_path: Path, confirm: bool) -> None:
    config = HarnessConfig.model_validate_json(json.dumps(config_data()))
    with pytest.raises(ValueError, match="test_run_requires_confirmation_and_freeze"):
        authorize_run(
            config=config,
            split="test",
            suite_id="T",
            split_path=tmp_path / "does-not-exist",
            repo_root=tmp_path,
            confirm_one_shot_test_run=confirm,
            pilot_freeze_path=None,
        )
    assert list(tmp_path.iterdir()) == []

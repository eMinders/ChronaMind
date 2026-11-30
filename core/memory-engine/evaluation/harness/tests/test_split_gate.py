"""B-09 / V2-D42: gate G-TS refuses tampered or unfrozen test splits before any read."""

import shutil
from pathlib import Path

import pytest

from evaluation.harness import split_gate
from evaluation.harness.split_gate import (
    ALL_SUITES,
    SplitGateError,
    authorize_confirmatory_run,
    check_integrity,
    frozen_coverage,
)
from evaluation.harness.tests.test_guard_extended import FrozenFixture
from evaluation.harness.tests.test_guard_extended import frozen as frozen
from research.benchmarks.splits.freeze import FREEZE_LIST_PATH, SPLITS_DIR


def copy_splits(tmp_path: Path) -> tuple[Path, Path]:
    splits = tmp_path / "splits"
    shutil.copytree(SPLITS_DIR, splits, ignore=shutil.ignore_patterns("__pycache__"))
    return splits, splits / FREEZE_LIST_PATH.name


def test_repository_splits_pass_the_integrity_gate() -> None:
    report = check_integrity()
    assert report.integrity_passed, report.failure
    assert len(report.frozen_digests) == 9
    assert report.unfrozen_suites == ()


def test_every_declared_suite_is_frozen() -> None:
    assert len(ALL_SUITES) == 11
    assert frozen_coverage() == ()


def test_a_new_suite_without_a_frozen_split_fails_coverage() -> None:
    """Adding a suite without freezing it must fail the gate."""
    report = check_integrity(suites=(*ALL_SUITES, "unregistered"))
    assert not report.integrity_passed and report.unfrozen_suites == ("unregistered",)


def test_a_modified_split_file_fails_integrity(tmp_path: Path) -> None:
    splits, freeze_list = copy_splits(tmp_path)
    target = splits / "own_D.yaml"
    target.write_text(target.read_text(encoding="utf-8").replace("test", "tset", 1), encoding="utf-8")
    report = check_integrity(splits_dir=splits, freeze_list_path=freeze_list)
    assert not report.integrity_passed and report.failure is not None


def test_a_missing_split_file_fails_coverage_and_integrity(tmp_path: Path) -> None:
    splits, freeze_list = copy_splits(tmp_path)
    (splits / "own_I.yaml").unlink()
    report = check_integrity(splits_dir=splits, freeze_list_path=freeze_list)
    assert not report.integrity_passed
    assert "I" in report.unfrozen_suites


@pytest.mark.parametrize("integrity_passed", [True, False])
def test_confirmatory_integrity_runs_under_the_claim(
    frozen: FrozenFixture, monkeypatch: pytest.MonkeyPatch, integrity_passed: bool
) -> None:
    root = frozen.root / "runs"
    checked = []

    def integrity(**_: object) -> split_gate.GateReport:
        (claim,) = (root / ".one-shot").glob("*.json")
        checked.append(claim)
        return split_gate.GateReport(integrity_passed, {}, (), None)

    monkeypatch.setattr(split_gate, "check_integrity", integrity)

    def authorize() -> split_gate.Authorization:
        return authorize_confirmatory_run(
            config=frozen.config,
            suite_id="P",
            repo_root=frozen.root,
            pilot_freeze_path=frozen.freeze,
            confirm_one_shot_test_run=True,
            splits_dir=frozen.root,
            output_root=root,
        )

    if integrity_passed:
        assert authorize().suite_id == "P"
    else:
        with pytest.raises(SplitGateError, match="test_split_integrity_gate_failed"):
            authorize()
    with pytest.raises(ValueError, match="one_shot_test_run_already_claimed"):
        authorize()
    assert len(checked) == 1


def test_missing_freeze_refuses_before_integrity(frozen: FrozenFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(**_: object) -> None:
        pytest.fail("integrity read before authorization")

    monkeypatch.setattr(split_gate, "check_integrity", forbidden)
    with pytest.raises(FileNotFoundError):
        authorize_confirmatory_run(
            config=frozen.config,
            suite_id="P",
            repo_root=frozen.root,
            pilot_freeze_path=frozen.root / "no-envelope.json",
            confirm_one_shot_test_run=True,
            output_root=frozen.root / "runs",
            splits_dir=frozen.root,
        )
    assert not (frozen.root / "runs").exists()

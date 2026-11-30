"""B-09 / V2-D42: gate G-TS refuses tampered or unfrozen test splits before any read."""

import hashlib
import json
import os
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
from research.benchmarks.splits import freeze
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

    def integrity(suite_id: str, *_: object) -> None:
        (claim,) = (root / ".one-shot").glob("*.json")
        assert json.loads(claim.read_bytes())["suite_id"] == suite_id == "P"
        checked.append(claim)
        if not integrity_passed:
            raise ValueError("synthetic mismatch")

    monkeypatch.setattr(split_gate, "verify_frozen_suite", integrity)

    def authorize() -> split_gate.Authorization:
        return authorize_confirmatory_run(
            config=frozen.config,
            suite_id="P",
            repo_root=frozen.root,
            pilot_freeze_path=frozen.freeze,
            confirm_one_shot_test_run=True,
            splits_dir=frozen.root,
            freeze_list_path=frozen.signed_list,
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
    def forbidden(*_: object) -> None:
        pytest.fail("integrity read before authorization")

    monkeypatch.setattr(split_gate, "verify_frozen_suite", forbidden)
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


@pytest.mark.parametrize("record_dataset_digest", [True, False])
def test_locomo_authorization_only_reads_and_regenerates_its_claimed_split(
    frozen: FrozenFixture, monkeypatch: pytest.MonkeyPatch, record_dataset_digest: bool
) -> None:
    dataset = frozen.root / "conversations.json"
    dataset.write_text(json.dumps([{"sample_id": str(i), "qa": []} for i in range(5)]), encoding="utf-8")
    dataset_sha = hashlib.sha256(dataset.read_bytes()).hexdigest()
    monkeypatch.setattr(freeze, "load_locomo_manifest", lambda _: {freeze.LOCOMO_FILENAME: dataset_sha})
    monkeypatch.setattr(freeze, "ensure_locomo_file", lambda **_: dataset)
    expected = freeze.build_locomo_split()
    split = frozen.root / "locomo.yaml"
    split.write_bytes(freeze.serialize_split_yaml(expected).encode())
    split_sha = hashlib.sha256(split.read_bytes()).hexdigest()
    frozen.document["dataset_split_sha256"]["LoCoMo"] = split_sha
    digests = [split_sha, expected.split_payload_sha256]
    if record_dataset_digest:
        digests.append(dataset_sha)
    frozen.signed_list.write_text("\n".join(digests), encoding="utf-8")
    frozen.document["freeze_list_sha256"] = hashlib.sha256(frozen.signed_list.read_bytes()).hexdigest()
    frozen.retag()

    def forbidden(*_: object, **__: object) -> None:
        pytest.fail("unrelated split regeneration during LoCoMo authorization")

    monkeypatch.setattr(freeze, "build_all_splits", forbidden)
    monkeypatch.setattr(freeze, "build_longmemeval_split", forbidden)
    monkeypatch.setattr(freeze, "build_own_suite_split", forbidden)
    read_bytes = Path.read_bytes
    read_text = Path.read_text
    reads: list[Path] = []

    def check_read(path: Path) -> None:
        assert path != frozen.split, "unclaimed own_P split read"
        if path in (split, dataset):
            (claim,) = (frozen.root / "runs/.one-shot").glob("*.json")
            assert json.loads(read_bytes(claim))["suite_id"] == "LoCoMo"
            reads.append(path)

    def checked_bytes(path: Path) -> bytes:
        check_read(path)
        return read_bytes(path)

    def checked_text(path: Path, encoding: str) -> str:
        check_read(path)
        return read_text(path, encoding=encoding)

    monkeypatch.setattr(Path, "read_bytes", checked_bytes)
    monkeypatch.setattr(Path, "read_text", checked_text)

    def authorize() -> split_gate.Authorization:
        return authorize_confirmatory_run(
            config=frozen.config,
            suite_id="LoCoMo",
            repo_root=frozen.root,
            pilot_freeze_path=frozen.freeze,
            confirm_one_shot_test_run=True,
            output_root=frozen.root / "runs",
            splits_dir=frozen.root,
            freeze_list_path=frozen.signed_list,
        )

    if record_dataset_digest:
        assert authorize().dataset_split_sha256 == split_sha
    else:
        with pytest.raises(SplitGateError) as error:
            authorize()
        assert "dataset_sha256_missing_from_freeze_list" in str(error.value.__cause__)
    assert {split, dataset} == set(reads)
    reads.clear()
    with pytest.raises(ValueError, match="already_claimed"):
        authorize()
    assert not reads


@pytest.mark.parametrize("alias", ["envelope", "signed_list", "split", "j5_list"])
def test_an_unrelated_split_cannot_be_opened_via_an_alias(
    frozen: FrozenFixture, monkeypatch: pytest.MonkeyPatch, alias: str
) -> None:
    target = frozen.root / "own_G.yaml"
    if alias == "split":
        os.link(frozen.split, target)
    else:
        target.write_bytes(b"synthetic G split")
    frozen.document["dataset_split_sha256"]["G"] = hashlib.sha256(target.read_bytes()).hexdigest()
    if alias == "signed_list":
        frozen.document["freeze_list_path"] = frozen.split.name
    frozen.retag()
    original = Path.read_bytes

    def guarded(path: Path) -> bytes:
        assert not path.samefile(frozen.split), "unclaimed P split opened"
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", guarded)
    expected_error = "test_split_integrity_gate_failed" if alias == "j5_list" else "overlaps_split"
    with pytest.raises(ValueError, match=expected_error):
        authorize_confirmatory_run(
            config=frozen.config,
            suite_id="G",
            repo_root=frozen.root,
            pilot_freeze_path=frozen.split if alias == "envelope" else frozen.freeze,
            confirm_one_shot_test_run=True,
            output_root=frozen.root / "runs",
            splits_dir=frozen.root,
            freeze_list_path=frozen.split if alias == "j5_list" else frozen.signed_list,
        )
    claims = list((frozen.root / "runs/.one-shot").glob("*.json"))
    assert [json.loads(original(claim))["suite_id"] for claim in claims] == (["G"] if alias == "j5_list" else [])

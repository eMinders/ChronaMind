"""Fail-closed test authorization and durable local one-shot claims.

Attestations are reviewed human records, not cryptographic identity verification.
RL-100 owns the actual pilot, signed FREEZE_LIST, parameters and research gates.
"""

import hashlib
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, Field, field_validator, model_validator

from evaluation.harness.config import HarnessConfig, canonical_json
from evaluation.harness.models import Record, Split, SuiteId
from evaluation.harness.paths import directory, reject_links


class Signoff(Record):
    role: Literal["methodology_owner", "project_lead", "supervisor"]
    signer: str = Field(min_length=1)
    signed_at: AwareDatetime

    @field_validator("signer")
    @classmethod
    def completed_attestation(cls, value: str) -> str:
        if not value.strip() or value.strip().lower() in {"pending", "todo", "unsigned", "n/a", "none"}:
            raise ValueError("completed_human_attestation_required")
        return value


class PilotFreeze(Record):
    """Versioned envelope accompanying RL-100's signed human-readable FREEZE_LIST."""

    schema_version: Literal[1]
    task: Literal["RL-100"]
    status: Literal["frozen"]
    git_tag: str = Field(min_length=1)
    config_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    dataset_split_sha256: dict[SuiteId, str]
    freeze_list_path: str = Field(min_length=1)
    freeze_list_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    signatures: tuple[Signoff, ...]

    @model_validator(mode="after")
    def require_all_signatures(self) -> "PilotFreeze":
        if {s.role for s in self.signatures} != {"methodology_owner", "project_lead", "supervisor"}:
            raise ValueError("all_rl100_signoffs_required")
        if len(self.signatures) != 3 or len({s.signer.strip().casefold() for s in self.signatures}) != 3:
            raise ValueError("distinct_human_signoffs_required")
        if not self.dataset_split_sha256 or any(
            len(value) != 64 or any(c not in "0123456789abcdef" for c in value)
            for value in self.dataset_split_sha256.values()
        ):
            raise ValueError("invalid_frozen_split_digest")
        return self


class Authorization(Record):
    split: Split
    suite_id: SuiteId
    config_sha256: str
    dataset_split_sha256: str
    pilot_freeze_sha256: str | None = None
    freeze_git_tag: str | None = None
    freeze_git_commit: str | None = None
    prospective_edition: str | None = None

    @property
    def claim_filename(self) -> str:
        identity = {
            "config_sha256": self.config_sha256,
            "dataset_split_sha256": self.dataset_split_sha256,
            "suite_id": self.suite_id,
        }
        if self.prospective_edition is not None:
            identity = {"suite_id": self.suite_id, "prospective_edition": self.prospective_edition}
        digest = hashlib.sha256(canonical_json(identity)).hexdigest()
        return f"{digest}.json"


def _inside(path: Path, repo_root: Path) -> str:
    reject_links(path)
    return path.absolute().relative_to(repo_root.absolute()).as_posix()


def _git(repo_root: Path, *arguments: str) -> bytes:
    result = subprocess.run(["git", *arguments], cwd=repo_root, capture_output=True, timeout=15, check=False)
    if result.returncode or len(result.stdout) > 2_000_000:
        raise ValueError("freeze_git_verification_failed")
    return result.stdout


def reject_split_overlap(path: Path, splits: tuple[Path, ...]) -> None:
    """Compare file identities without opening any protected split."""
    identity = path.stat()
    for split in splits:
        try:
            other = split.stat()
        except FileNotFoundError:
            continue
        if os.path.samestat(identity, other):
            raise ValueError("freeze_record_overlaps_split")


def authorize_run(
    *,
    config: HarnessConfig,
    split: Split,
    suite_id: SuiteId,
    split_path: Path,
    repo_root: Path,
    confirm_one_shot_test_run: bool = False,
    pilot_freeze_path: Path | None = None,
    output_root: Path | None = None,
    unrelated_splits: tuple[Path, ...] = (),
    prospective_edition: str | None = None,
    expected_freeze_list: Path | None = None,
) -> Authorization:
    """Check explicit confirmation before accessing the test split at all."""
    if split not in {"dev", "test"}:
        raise ValueError("invalid_split")
    if split == "test" and (confirm_one_shot_test_run is not True or pilot_freeze_path is None):
        raise ValueError("test_run_requires_confirmation_and_freeze")
    config_sha = config.execution_sha256()
    split_relative = _inside(split_path, repo_root)
    if split == "dev":
        return Authorization(
            split=split,
            suite_id=suite_id,
            config_sha256=config_sha,
            dataset_split_sha256=hashlib.sha256(split_path.read_bytes()).hexdigest(),
        )
    if pilot_freeze_path is None:  # Also narrows the public union for type checkers.
        raise ValueError("pilot_freeze_required")
    freeze_relative = _inside(pilot_freeze_path, repo_root)
    reject_split_overlap(split_path, unrelated_splits)
    protected_splits = (split_path, *unrelated_splits)
    reject_split_overlap(pilot_freeze_path, protected_splits)
    if pilot_freeze_path.stat().st_size > 65_536:
        raise ValueError("pilot_freeze_envelope_too_large")
    raw = pilot_freeze_path.read_bytes()
    freeze = PilotFreeze.model_validate_json(raw)
    if freeze.config_sha256 != config_sha:
        raise ValueError("pilot_freeze_config_mismatch")
    if suite_id not in freeze.dataset_split_sha256:
        raise ValueError("suite_not_frozen")
    if any(s.signed_at > datetime.now(UTC) for s in freeze.signatures):
        raise ValueError("future_signoff_not_allowed")
    tag = f"refs/tags/{freeze.git_tag}"
    _git(repo_root, "check-ref-format", tag)
    commit = _git(repo_root, "rev-parse", "--verify", f"{tag}^{{commit}}").decode("ascii").strip()
    if _git(repo_root, "show", f"{commit}:{freeze_relative}") != raw:
        raise ValueError("freeze_envelope_not_committed_at_tag")
    freeze_list = repo_root / freeze.freeze_list_path
    if expected_freeze_list is not None and freeze_list != expected_freeze_list:
        raise ValueError("unexpected_freeze_list_path")
    list_relative = _inside(freeze_list, repo_root)
    reject_split_overlap(freeze_list, protected_splits)
    list_bytes = freeze_list.read_bytes()
    if hashlib.sha256(list_bytes).hexdigest() != freeze.freeze_list_sha256:
        raise ValueError("signed_freeze_list_hash_mismatch")
    if _git(repo_root, "show", f"{commit}:{list_relative}") != list_bytes:
        raise ValueError("signed_freeze_list_not_committed_at_tag")
    # The freeze envelope supplies the digest used for the durable one-shot claim. The
    # test split itself is deliberately deferred until after that claim is fsynced.
    authorization = Authorization(
        split=split,
        suite_id=suite_id,
        config_sha256=config_sha,
        dataset_split_sha256=freeze.dataset_split_sha256[suite_id],
        pilot_freeze_sha256=hashlib.sha256(raw).hexdigest(),
        freeze_git_tag=freeze.git_tag,
        freeze_git_commit=commit,
        prospective_edition=prospective_edition,
    )
    if output_root is None:
        raise ValueError("one_shot_runs_root_required")
    if prospective_edition is not None:
        # Keep the legacy config/split claim as well as the cross-config edition claim.
        claim_test_run(output_root, authorization.model_copy(update={"prospective_edition": None}))
    claim_test_run(output_root, authorization)
    split_bytes = split_path.read_bytes()
    if hashlib.sha256(split_bytes).hexdigest() != authorization.dataset_split_sha256:
        raise ValueError("frozen_dataset_split_hash_mismatch")
    if _git(repo_root, "show", f"{commit}:{split_relative}") != split_bytes:
        raise ValueError("dataset_split_not_committed_at_tag")
    return authorization


def claim_test_run(root: Path, authorization: Authorization) -> Path | None:
    """Persist a claim before dispatch; crashes do not silently authorize a rerun.

    A canonical shared runs root is required. This is local coordination, not a
    distributed lock or a substitute for human one-shot research authorization.
    """
    if authorization.split == "dev":
        return None
    claim_dir = root / ".one-shot"
    existing_parent = root.absolute().parent
    while not existing_parent.exists():
        existing_parent = existing_parent.parent
    destination = directory(claim_dir) / authorization.claim_filename
    reject_links(destination)
    try:
        with destination.open("xb") as stream:
            stream.write(canonical_json(authorization.model_dump(mode="json")))
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as exc:
        raise ValueError("one_shot_test_run_already_claimed") from exc
    if os.name != "nt":
        # Persist each directory entry created by mkdir(parents=True), including the runs root.
        parent = destination.absolute().parent
        while True:
            descriptor = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            if parent == existing_parent:
                break
            parent = parent.parent
    return destination

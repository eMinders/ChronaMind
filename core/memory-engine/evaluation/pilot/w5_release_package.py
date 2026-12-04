"""Verify W5 release metadata and detached offline attestations.

This module validates metadata only. It does not read partitions, contact a provider,
or enroll rows in PostgreSQL. The signed package is the canonical JSON encoding of
``payload`` in the metadata document. Reviewer and owner signatures use OpenSSH's
``ssh-keygen -Y`` verifier against explicitly supplied pinned trust files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import AwareDatetime, Field, field_validator, model_validator

from evaluation.harness.config import canonical_json
from evaluation.harness.models import Record
from evaluation.harness.paths import reject_links

_NAMESPACE = "chronamind-w5-release"
_SHA256 = r"^[a-f0-9]{64}$"
_REVISION = r"^([0-9a-f]{40}|[0-9a-f]{64})$"
_LOGIN = r"^[A-Za-z_][A-Za-z0-9_]{0,62}$"


def _hash(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


class TaggedArtifact(Record):
    tag: str = Field(min_length=1)
    sha256: str = Field(pattern=_SHA256)


class Window(Record):
    opens_at: AwareDatetime
    closes_at: AwareDatetime

    @model_validator(mode="after")
    def bounded_utc(self) -> Window:
        if self.opens_at.utcoffset() != timedelta(0) or self.closes_at.utcoffset() != timedelta(0):
            raise ValueError("release_window_must_be_utc")
        if self.closes_at <= self.opens_at:
            raise ValueError("release_window_must_be_ordered")
        if self.closes_at - self.opens_at > timedelta(days=7):
            raise ValueError("release_window_exceeds_bound")
        return self


class CustodyEvidence(Record):
    observed_public_sha256: str = Field(pattern=_SHA256)
    observed_sealed_sha256: str = Field(pattern=_SHA256)
    acl_snapshot_sha256: str = Field(pattern=_SHA256)
    access_ledger_sha256: str = Field(pattern=_SHA256)
    reconciled_at: AwareDatetime
    identity: str = Field(min_length=1)
    access_logs_reconciled: Literal[True]
    disjoint_lineage_verified: Literal[True]
    acl_separation_verified: Literal[True]
    unresolved_gaps: Literal[0]


class SplitGate(Record):
    gate: Literal["G-TS"]
    suite: Literal["P", "U"]
    edition: str
    public_sha256: str = Field(pattern=_SHA256)
    sealed_sha256: str = Field(pattern=_SHA256)
    integrity_passed: Literal[True]
    coverage_passed: Literal[True]
    completed_at: AwareDatetime


class SuiteMetadata(Record):
    split_gate_sha256: str = Field(pattern=_SHA256)
    suite: Literal["P", "U"]
    edition: str = Field(min_length=1)
    public_sha256: str = Field(pattern=_SHA256)
    sealed_sha256: str = Field(pattern=_SHA256)
    grid_count: int = Field(gt=0)
    grid_sha256: str = Field(pattern=_SHA256)
    publisher_login: str = Field(pattern=_LOGIN)
    scorer_login: str = Field(pattern=_LOGIN)
    window: Window
    custody: CustodyEvidence
    methodology_owner_decision: Literal["eligible"]
    supervisor_decision: Literal["eligible"]

    @field_validator("edition")
    @classmethod
    def nonblank_edition(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("nonblank_edition_required")
        return value

    @model_validator(mode="after")
    def separate_logins(self) -> SuiteMetadata:
        if self.publisher_login == self.scorer_login:
            raise ValueError("publisher_and_scorer_must_differ")
        if (self.public_sha256, self.sealed_sha256) != (
            self.custody.observed_public_sha256,
            self.custody.observed_sealed_sha256,
        ):
            raise ValueError("partition_reconciliation_mismatch")
        return self


class ReviewerAttestation(Record):
    role: Literal["methodology_owner", "project_lead", "supervisor"]
    identity: str = Field(min_length=1)
    trust_path: str = Field(min_length=1)
    signature_path: str = Field(min_length=1)
    signed_at: AwareDatetime


class OwnerAuthorization(Record):
    suite: Literal["P", "U"]
    identity: str = Field(min_length=1)
    trust_path: str = Field(min_length=1)
    signature_path: str = Field(min_length=1)
    authorized_at: AwareDatetime
    operator_login: str = Field(pattern=_LOGIN)


class ReleasePayload(Record):
    protocol: TaggedArtifact
    freeze: TaggedArtifact
    config: TaggedArtifact
    scorer: TaggedArtifact
    artifact_paths_sha256: str = Field(pattern=_SHA256)
    immutable_revision: str = Field(pattern=_REVISION)
    provider: str = Field(min_length=1)
    endpoints: tuple[str, ...] = Field(min_length=1)
    custody_authority: str = Field(min_length=1)
    suites: tuple[SuiteMetadata, ...] = Field(min_length=2, max_length=2)

    @field_validator("provider")
    @classmethod
    def nonblank_provider(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("provider_required")
        return value

    @field_validator("endpoints")
    @classmethod
    def canonical_endpoints(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("duplicate_provider_endpoint")
        for endpoint in value:
            parsed = urlsplit(endpoint)
            if (
                parsed.scheme != "https"
                or not parsed.netloc
                or parsed.username
                or parsed.password
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("canonical_https_endpoint_required")
            if endpoint != urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path or "/", "", "")):
                raise ValueError("noncanonical_provider_endpoint")
        return value

    @field_validator("custody_authority")
    @classmethod
    def canonical_authority(cls, value: str) -> str:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("canonical_custody_authority_required")
        canonical = urlunsplit(("https", parsed.netloc.lower(), parsed.path or "/", "", ""))
        if value != canonical:
            raise ValueError("noncanonical_custody_authority")
        return value

    @model_validator(mode="after")
    def distinct_suites(self) -> ReleasePayload:
        if {suite.suite for suite in self.suites} != {"P", "U"}:
            raise ValueError("both_w5_suites_required")
        if len({login for suite in self.suites for login in (suite.publisher_login, suite.scorer_login)}) != 4:
            raise ValueError("publisher_and_scorer_must_differ")
        if len({suite.edition for suite in self.suites}) != 2:
            raise ValueError("distinct_suite_editions_required")
        return self


class ReleaseMetadata(Record):
    schema_version: Literal[2]
    package_sha256: str = Field(pattern=_SHA256)
    payload: ReleasePayload
    reviewers: tuple[ReviewerAttestation, ...] = Field(min_length=3, max_length=3)
    owner_authorizations: tuple[OwnerAuthorization, ...] = Field(min_length=2, max_length=2)


class EnrollmentMetadata(Record):
    """The exact per-suite values a custodian may use for an enrollment row."""

    split_gate_sha256: str
    suite: Literal["P", "U"]
    edition: str
    package_sha256: str
    public_sha256: str
    sealed_sha256: str
    grid_count: int
    grid_sha256: str
    publisher_login: str
    scorer_login: str
    opens_at: AwareDatetime
    closes_at: AwareDatetime
    provider: str
    endpoints: tuple[str, ...]
    custody_authority: str
    immutable_revision: str


def _canonical_payload(payload: ReleasePayload) -> bytes:
    return canonical_json(payload.model_dump(mode="json"))


def _safe_path(root: Path, relative: str) -> Path:
    candidate = PurePosixPath(relative)
    if candidate.is_absolute() or ".." in candidate.parts or not relative:
        raise ValueError("attestation_path_must_be_relative")
    resolved_root = root.resolve()
    resolved = (resolved_root / Path(*candidate.parts)).resolve()
    if resolved != resolved_root and resolved_root not in resolved.parents:
        raise ValueError("attestation_path_outside_trust_root")
    reject_links(root / Path(*candidate.parts))
    return resolved


def _verify_signature(data: bytes, identity: str, trust_path: Path, signature_path: Path) -> None:
    result = subprocess.run(
        [
            "ssh-keygen",
            "-Y",
            "verify",
            "-f",
            str(trust_path),
            "-I",
            identity,
            "-n",
            _NAMESPACE,
            "-s",
            str(signature_path),
        ],
        input=data,
        capture_output=True,
        check=False,
        timeout=10,
    )
    if result.returncode != 0:
        raise ValueError("release_signature_invalid")


def _trust_identity(path: Path, expected: str) -> str:
    try:
        lines = [
            line.strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        ]
    except OSError:
        raise ValueError("pinned_trust_file_unavailable") from None
    fields = lines[0].split() if len(lines) == 1 else []
    if len(fields) < 3 or fields[0] != expected or fields[1] != "ssh-ed25519":
        raise ValueError("pinned_trust_identity_mismatch")
    return fields[2]


def _review_bytes(payload: ReleasePayload, review: ReviewerAttestation) -> bytes:
    return canonical_json(
        dict(
            package_sha256=_hash(_canonical_payload(payload)),
            role=review.role,
            identity=review.identity,
            signed_at=review.model_dump(mode="json")["signed_at"],
        )
    )


def _owner_bytes(payload: ReleasePayload, authorization: OwnerAuthorization) -> bytes:
    suite = next(item for item in payload.suites if item.suite == authorization.suite)
    return canonical_json(
        {
            "package_sha256": _hash(_canonical_payload(payload)),
            "suite": suite.suite,
            "edition": suite.edition,
            "window": suite.window.model_dump(mode="json"),
            "operator_login": authorization.operator_login,
            "owner_identity": authorization.identity,
            "authorized_at": authorization.model_dump(mode="json")["authorized_at"],
            "publisher_login": suite.publisher_login,
            "scorer_login": suite.scorer_login,
            "provider": payload.provider,
            "endpoints": payload.endpoints,
            "custody_authority": payload.custody_authority,
            "grid_sha256": suite.grid_sha256,
        }
    )


class ArtifactPaths(Record):
    protocol: str
    freeze: str
    config: str
    scorer: str


def _git(repository: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "--no-replace-objects", "--literal-pathspecs", "-C", str(repository), *args],
        capture_output=True,
        check=False,
        timeout=30,
    )
    if result.returncode:
        raise ValueError("release_git_object_unavailable")
    return result.stdout


def _verify_artifacts(payload: ReleasePayload, repository: Path, trust_root: Path) -> None:
    raw_paths = _safe_path(trust_root, "artifact_paths.json").read_bytes()
    if _hash(raw_paths) != payload.artifact_paths_sha256:
        raise ValueError("release_artifact_paths_digest_mismatch")
    paths = ArtifactPaths.model_validate_json(raw_paths)
    if Path(_git(repository, "rev-parse", "--show-toplevel").decode().rstrip("\n")) != repository.resolve():
        raise ValueError("release_repository_root_required")
    revision = payload.immutable_revision
    if _git(repository, "rev-parse", "--verify", "HEAD^{commit}").decode().strip() != revision:
        raise ValueError("release_revision_mismatch")
    for name, relative in paths.model_dump().items():
        artifact: TaggedArtifact = getattr(payload, name)
        ref = f"refs/tags/{artifact.tag}"
        _git(repository, "check-ref-format", ref)
        if _git(repository, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip() != revision:
            raise ValueError("release_tag_revision_mismatch")
        path = _safe_path(repository, relative)
        entry = _git(repository, "ls-tree", "-z", revision, "--", relative).split(b"\t", 1)
        if len(entry) != 2 or entry[1] != relative.encode() + b"\0":
            raise ValueError("release_artifact_missing_from_revision")
        mode, kind, oid = entry[0].split()
        if mode not in (b"100644", b"100755") or kind != b"blob":
            raise ValueError("release_artifact_regular_file_required")
        if (
            _hash(_git(repository, "cat-file", "blob", oid.decode())) != artifact.sha256
            or _hash(path.read_bytes()) != artifact.sha256
        ):
            raise ValueError("release_artifact_digest_mismatch")

    if _git(
        repository,
        "-c",
        "core.fsmonitor=false",
        "status",
        "--porcelain=v1",
        "-z",
        "--ignored",
        "--untracked-files=all",
        "--ignore-submodules=none",
    ):
        raise ValueError("release_checkout_not_clean")
    if any(entry and not entry.startswith(b"H ") for entry in _git(repository, "ls-files", "-v", "-z").split(b"\0")):
        raise ValueError("release_checkout_index_masks_files")


def _custody_bytes(payload: ReleasePayload, suite: SuiteMetadata) -> bytes:
    return canonical_json(
        {
            "role": "custodian",
            "suite": suite.suite,
            "edition": suite.edition,
            "package_sha256": _hash(_canonical_payload(payload)),
        }
    )


def verify_release_package(
    metadata_path: Path, trust_root: Path, repository: Path, *, selected_suite: Literal["P", "U"] | None = None
) -> tuple[EnrollmentMetadata, ...]:
    """Validate a package and return immutable enrollment metadata for both suites."""
    metadata = ReleaseMetadata.model_validate_json(metadata_path.read_bytes())
    payload_bytes = _canonical_payload(metadata.payload)
    if _hash(payload_bytes) != metadata.package_sha256:
        raise ValueError("release_package_digest_mismatch")
    _verify_artifacts(metadata.payload, repository, trust_root)
    if {review.role for review in metadata.reviewers} != {"methodology_owner", "project_lead", "supervisor"}:
        raise ValueError("three_distinct_reviewer_roles_required")
    if len({review.identity for review in metadata.reviewers}) != 3:
        raise ValueError("duplicate_reviewer_identity")
    reviewer_trust_paths = {review.trust_path for review in metadata.reviewers}
    if len(reviewer_trust_paths) != 3:
        raise ValueError("independent_reviewer_trust_required")
    if len({review.signature_path for review in metadata.reviewers}) != 3:
        raise ValueError("duplicate_reviewer_signature_path")
    custody_trust = _safe_path(trust_root, "custodian.trust")
    first_review = min(review.signed_at for review in metadata.reviewers)
    signer_identities = {review.identity for review in metadata.reviewers}
    custody_keys = set()
    logins = {login for suite in metadata.payload.suites for login in (suite.publisher_login, suite.scorer_login)}
    for suite in metadata.payload.suites:
        evidence = suite.custody
        if evidence.identity in signer_identities | logins or evidence.reconciled_at > first_review:
            raise ValueError("invalid_custody_independence_or_time")
        gate_bytes = _safe_path(trust_root, f"{suite.suite}.split_gate.json").read_bytes()
        if _hash(gate_bytes) != suite.split_gate_sha256:
            raise ValueError("split_gate_evidence_mismatch")
        gate = SplitGate.model_validate_json(gate_bytes)
        if (
            (gate.suite, gate.edition, gate.public_sha256, gate.sealed_sha256)
            != (suite.suite, suite.edition, suite.public_sha256, suite.sealed_sha256)
            or gate.completed_at > evidence.reconciled_at
            or gate.completed_at >= suite.window.opens_at
        ):
            raise ValueError("split_gate_identity_or_time_mismatch")
        custody_keys.add(_trust_identity(custody_trust, evidence.identity))
        for label, expected in (
            ("acl_snapshot", evidence.acl_snapshot_sha256),
            ("access_ledger", evidence.access_ledger_sha256),
        ):
            content = _safe_path(trust_root, f"{suite.suite}.{label}").read_bytes()
            if not content.strip() or _hash(content) != expected:
                raise ValueError("custody_evidence_missing_or_mismatched")
        _verify_signature(
            _custody_bytes(metadata.payload, suite),
            evidence.identity,
            custody_trust,
            _safe_path(metadata_path.parent, f"{suite.suite}.custodian.sig"),
        )
    reviewer_keys: set[str] = set()
    for review in metadata.reviewers:
        if review.trust_path != f"{review.role}.trust" or review.signed_at > datetime.now(UTC):
            raise ValueError("invalid_review_binding")
        trust = _safe_path(trust_root, review.trust_path)
        key = _trust_identity(trust, review.identity)
        if key in reviewer_keys | custody_keys or review.identity in logins:
            raise ValueError("independent_reviewer_keys_required")
        reviewer_keys.add(key)
        signature = _safe_path(metadata_path.parent, review.signature_path)
        _verify_signature(_review_bytes(metadata.payload, review), review.identity, trust, signature)
    if {auth.suite for auth in metadata.owner_authorizations} != {"P", "U"}:
        raise ValueError("separate_suite_authorizations_required")
    reviewer_time = max(review.signed_at for review in metadata.reviewers)
    result: list[EnrollmentMetadata] = []
    for authorization in metadata.owner_authorizations:
        if authorization.trust_path != "project_owner.trust":
            raise ValueError("invalid_owner_trust_binding")
        if authorization.authorized_at <= reviewer_time or authorization.authorized_at > datetime.now(UTC):
            raise ValueError("owner_authorization_must_be_later")
        suite = next(item for item in metadata.payload.suites if item.suite == authorization.suite)
        if authorization.authorized_at >= suite.window.closes_at:
            raise ValueError("authorization_outside_execution_window")
        if authorization.operator_login != suite.publisher_login:
            raise ValueError("operator_must_match_publisher_login")
        trust = _safe_path(trust_root, authorization.trust_path)
        signature = _safe_path(metadata_path.parent, authorization.signature_path)
        owner_key = _trust_identity(trust, authorization.identity)
        if owner_key in reviewer_keys | custody_keys or authorization.identity in signer_identities | logins | {
            suite.custody.identity
        }:
            raise ValueError("independent_owner_required")
        _verify_signature(_owner_bytes(metadata.payload, authorization), authorization.identity, trust, signature)
        result.append(
            EnrollmentMetadata(
                split_gate_sha256=suite.split_gate_sha256,
                suite=suite.suite,
                edition=suite.edition,
                package_sha256=metadata.package_sha256,
                public_sha256=suite.public_sha256,
                sealed_sha256=suite.sealed_sha256,
                grid_count=suite.grid_count,
                grid_sha256=suite.grid_sha256,
                publisher_login=suite.publisher_login,
                scorer_login=suite.scorer_login,
                opens_at=suite.window.opens_at,
                closes_at=suite.window.closes_at,
                provider=metadata.payload.provider,
                endpoints=metadata.payload.endpoints,
                custody_authority=metadata.payload.custody_authority,
                immutable_revision=metadata.payload.immutable_revision,
            )
        )
    if selected_suite is not None:
        result = [item for item in result if item.suite == selected_suite]
    if not result or datetime.now(UTC) >= min(item.closes_at for item in result):
        raise ValueError("enrollment_window_expired")
    return tuple(sorted(result, key=lambda item: item.suite))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify an offline W5 release package")
    parser.add_argument("metadata", type=Path)
    parser.add_argument("--trust-root", required=True, type=Path)
    parser.add_argument(
        "--repository", required=True, type=Path, help="independently provisioned release checkout root"
    )
    parser.add_argument("--suite", choices=("P", "U"), help="emit only the selected suite for enrollment")
    args = parser.parse_args(argv)
    enrollments = verify_release_package(args.metadata, args.trust_root, args.repository, selected_suite=args.suite)
    print(json.dumps([item.model_dump(mode="json") for item in enrollments], sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

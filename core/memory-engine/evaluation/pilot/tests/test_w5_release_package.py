"""Offline W5 release-package verification with ephemeral SSH identities."""

import json
import subprocess
from datetime import UTC, datetime, timedelta, tzinfo
from hashlib import sha256
from pathlib import Path

import pytest

from evaluation.harness.config import canonical_json
from evaluation.pilot.w5_release_package import (
    OwnerAuthorization,
    ReleasePayload,
    ReviewerAttestation,
    _canonical_payload,
    _owner_bytes,
    _review_bytes,
    main,
    verify_release_package,
)
from evaluation.pilot.w5_release_statement import main as release_statement


def _key(root: Path, name: str) -> tuple[str, str]:
    private = root / name
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(private)],
        check=True,
        capture_output=True,
    )
    public = (private.with_suffix(".pub")).read_text().strip()
    identity = name
    (root / f"{name}.trust").write_text(f"{identity} {public.split(' ', 1)[0]} {public.split(' ', 1)[1]}\n")
    return identity, str(private)


def _sign(data: bytes, private: str, destination: Path) -> None:
    source = destination.with_suffix(".bytes")
    source.write_bytes(data)
    subprocess.run(
        ["ssh-keygen", "-q", "-Y", "sign", "-f", private, "-n", "chronamind-w5-release", str(source)],
        check=True,
        capture_output=True,
    )
    source.with_name(source.name + ".sig").replace(destination)
    source.unlink()


def _package(root: Path, *, wrong_blob: bool = False, expired: bool = False) -> tuple[Path, Path, ReleasePayload]:
    now = datetime.now(UTC).replace(microsecond=0)
    repository = root / "repo"
    repository.mkdir()
    trust_root = root / "trust"
    trust_root.mkdir()

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(repository), *args], text=True).strip()

    git("init", "-q")
    paths = {name: f"{name}.txt" for name in ("protocol", "freeze", "config", "scorer")}
    artifacts = {}
    for name, relative in paths.items():
        content = f"invented {name}\n".encode()
        (repository / relative).write_bytes(content)
        artifacts[name] = {"tag": f"w5-{name}-1", "sha256": sha256(content).hexdigest()}
    (repository / "dependency.py").write_text("answer = 1\n")
    (repository / ".gitignore").write_text("ignored.py\n")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "invented release")
    for artifact in artifacts.values():
        git("tag", artifact["tag"])
    (trust_root / "artifact_paths.json").write_bytes(canonical_json(paths))
    if wrong_blob:
        replacement = b"invented replacement"
        (repository / paths["protocol"]).write_bytes(replacement)
        artifacts["protocol"]["sha256"] = sha256(replacement).hexdigest()
    custodian, custody_key = _key(trust_root, "custodian")
    opens = now - timedelta(days=1) if expired else now

    def evidence(suite: str) -> dict:
        public = sha256(f"invented public partition {suite}".encode()).hexdigest()
        sealed = sha256(f"invented sealed partition {suite}".encode()).hexdigest()
        gate = canonical_json(
            dict(
                gate="G-TS",
                suite=suite,
                edition=f"own_{suite}-1",
                public_sha256=public,
                sealed_sha256=sealed,
                integrity_passed=True,
                coverage_passed=True,
                completed_at=(now - timedelta(days=2)).isoformat(),
            )
        )
        (trust_root / f"{suite}.split_gate.json").write_bytes(gate)
        values = {}
        for label in ("acl_snapshot", "access_ledger"):
            content = f"invented {suite} {label}".encode()
            (trust_root / f"{suite}.{label}").write_bytes(content)
            values[f"{label}_sha256"] = sha256(content).hexdigest()
        return {
            "split_gate_sha256": sha256(gate).hexdigest(),
            "public_sha256": public,
            "sealed_sha256": sealed,
            "methodology_owner_decision": "eligible",
            "supervisor_decision": "eligible",
            "custody": {
                **values,
                "observed_public_sha256": public,
                "observed_sealed_sha256": sealed,
                "identity": custodian,
                "reconciled_at": (now - timedelta(hours=3)).isoformat(),
                "disjoint_lineage_verified": True,
                "acl_separation_verified": True,
                "access_logs_reconciled": True,
                "unresolved_gaps": 0,
            },
        }

    payload = ReleasePayload.model_validate_json(
        canonical_json(
            {
                **artifacts,
                "immutable_revision": git("rev-parse", "HEAD"),
                "artifact_paths_sha256": sha256(canonical_json(paths)).hexdigest(),
                "provider": "pinned-provider",
                "endpoints": ["https://provider.example/v1"],
                "custody_authority": "https://custody.example/",
                "suites": [
                    {
                        "suite": "P",
                        "edition": "own_P-1",
                        **evidence("P"),
                        "grid_count": 4,
                        "grid_sha256": "7" * 64,
                        "publisher_login": "publisher_p",
                        "scorer_login": "scorer_p",
                        "window": {
                            "opens_at": opens.isoformat(),
                            "closes_at": (opens + timedelta(hours=2)).isoformat(),
                        },
                    },
                    {
                        "suite": "U",
                        "edition": "own_U-1",
                        **evidence("U"),
                        "grid_count": 4,
                        "grid_sha256": "a" * 64,
                        "publisher_login": "publisher_u",
                        "scorer_login": "scorer_u",
                        "window": {
                            "opens_at": opens.isoformat(),
                            "closes_at": (opens + timedelta(hours=3)).isoformat(),
                        },
                    },
                ],
            }
        )
    )
    for suite in payload.suites:
        statement = {
            "role": "custodian",
            "suite": suite.suite,
            "edition": suite.edition,
            "package_sha256": sha256(_canonical_payload(payload)).hexdigest(),
        }
        _sign(canonical_json(statement), custody_key, root / f"{suite.suite}.custodian.sig")
    reviewer_rows = []
    reviewers = []
    roles = ("methodology_owner", "project_lead", "supervisor")
    names = ("review-a", "review-b", "review-c")
    for role, name in zip(roles, names, strict=True):
        identity, private = _key(trust_root, name)
        (trust_root / f"{name}.trust").rename(trust_root / f"{role}.trust")
        reviewers.append((identity, private))
        reviewer_rows.append(
            {
                "role": role,
                "identity": identity,
                "trust_path": f"{role}.trust",
                "signature_path": f"{name}.sig",
                "signed_at": (now - timedelta(hours=2)).isoformat(),
            }
        )
    owner_rows = []
    owners = []
    identity, private = _key(trust_root, "project_owner")
    for suite, name in (("P", "owner-p"), ("U", "owner-u")):
        owners.append((identity, private))
        owner_rows.append(
            {
                "suite": suite,
                "identity": identity,
                "trust_path": "project_owner.trust",
                "signature_path": f"{name}.sig",
                "authorized_at": (now - timedelta(hours=1)).isoformat(),
                "operator_login": f"publisher_{suite.lower()}",
            }
        )
    package_digest = sha256(_canonical_payload(payload)).hexdigest()
    for row, (_, private) in zip(reviewer_rows, reviewers, strict=True):
        _sign(
            _review_bytes(payload, ReviewerAttestation.model_validate_json(canonical_json(row))),
            private,
            root / row["signature_path"],
        )
    for row, (_, private) in zip(owner_rows, owners, strict=True):
        _sign(
            _owner_bytes(payload, OwnerAuthorization.model_validate_json(canonical_json(row))),
            private,
            root / row["signature_path"],
        )
    metadata = root / "metadata.json"
    metadata.write_bytes(
        canonical_json(
            {
                "schema_version": 2,
                "package_sha256": package_digest,
                "payload": payload.model_dump(mode="json"),
                "reviewers": reviewer_rows,
                "owner_authorizations": owner_rows,
            }
        )
    )
    return metadata, trust_root, payload


def test_release_cli_emits_only_verified_rows(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    metadata, trust_root, payload = _package(tmp_path)
    args = [str(metadata), "--trust-root", str(trust_root), "--repository", str(tmp_path / "repo")]
    assert main(args) == 0
    assert [(row["suite"], row["immutable_revision"]) for row in json.loads(capsys.readouterr().out)] == [
        (suite, payload.immutable_revision) for suite in ("P", "U")
    ]
    (trust_root / "U.access_ledger").write_bytes(b"")
    with pytest.raises(ValueError, match="custody_evidence_missing_or_mismatched"):
        main(args)
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("name", ["protocol", "freeze", "config", "scorer"])
def test_rejects_changed_working_file_with_valid_signatures(tmp_path: Path, name: str) -> None:
    metadata, trust_root, _ = _package(tmp_path)
    (tmp_path / "repo" / f"{name}.txt").write_bytes(b"changed")
    with pytest.raises(ValueError, match="release_artifact_digest_mismatch"):
        verify_release_package(metadata, trust_root, tmp_path / "repo")


@pytest.mark.parametrize("failure", ["revision", "tag", "missing-tag"])
def test_rejects_wrong_checkout_or_tag(tmp_path: Path, failure: str) -> None:
    metadata, trust_root, payload = _package(tmp_path)
    repo = tmp_path / "repo"
    git = ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
    if failure == "missing-tag":
        subprocess.run([*git, "tag", "-d", payload.freeze.tag], check=True)
    else:
        subprocess.run([*git, "commit", "--allow-empty", "-qm", "other"], check=True)
        if failure == "tag":
            subprocess.run([*git, "tag", "-f", payload.freeze.tag], check=True)
            subprocess.run([*git, "checkout", "-q", payload.immutable_revision], check=True)
    with pytest.raises(ValueError, match="release_(revision_mismatch|tag_revision_mismatch|git_object_unavailable)"):
        verify_release_package(metadata, trust_root, repo)


@pytest.mark.parametrize(
    "field,value",
    [
        ("methodology_owner_decision", "under_review"),
        ("supervisor_decision", "unenrolled"),
        ("observed_public_sha256", "f" * 64),
        ("observed_sealed_sha256", "f" * 64),
        ("access_logs_reconciled", False),
        ("unresolved_gaps", 1),
        ("disjoint_lineage_verified", False),
        ("acl_separation_verified", False),
    ],
)
def test_rejects_inadequate_suite_evidence(tmp_path: Path, field: str, value: object) -> None:
    metadata, trust_root, _ = _package(tmp_path)
    document = json.loads(metadata.read_text())
    suite = document["payload"]["suites"][1]
    (suite if field.endswith("decision") else suite["custody"])[field] = value
    metadata.write_bytes(canonical_json(document))
    with pytest.raises(ValueError, match="literal_error|partition_reconciliation_mismatch"):
        verify_release_package(metadata, trust_root, tmp_path / "repo")


@pytest.mark.parametrize("evidence", ["acl_snapshot", "access_ledger"])
def test_rejects_substituted_evidence(tmp_path: Path, evidence: str) -> None:
    metadata, trust_root, _ = _package(tmp_path)
    (trust_root / f"P.{evidence}").write_bytes((trust_root / f"U.{evidence}").read_bytes())
    with pytest.raises(ValueError, match="custody_evidence_missing_or_mismatched"):
        verify_release_package(metadata, trust_root, tmp_path / "repo")


def test_rejects_owner_authorization_after_execution_window(tmp_path: Path) -> None:
    metadata, trust, _ = _package(tmp_path, expired=True)
    with pytest.raises(ValueError, match="authorization_outside_execution_window"):
        verify_release_package(metadata, trust, tmp_path / "repo")


def test_enrollment_refuses_a_valid_signature_once_the_window_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    metadata, trust, payload = _package(tmp_path)

    class AtClose(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return payload.suites[0].window.closes_at

    monkeypatch.setattr("evaluation.pilot.w5_release_package.datetime", AtClose)
    with pytest.raises(ValueError, match="enrollment_window_expired"):
        main([str(metadata), "--trust-root", str(trust), "--repository", str(tmp_path / "repo")])
    assert capsys.readouterr().out == ""
    args = [str(metadata), "--trust-root", str(trust), "--repository", str(tmp_path / "repo")]
    with pytest.raises(ValueError, match="enrollment_window_expired"):
        main([*args, "--suite", "P"])
    assert main([*args, "--suite", "U"]) == 0
    assert [item["suite"] for item in json.loads(capsys.readouterr().out)] == ["U"]


def test_checks_committed_blob_even_if_working_file_matches(tmp_path: Path) -> None:
    metadata, trust, _ = _package(tmp_path, wrong_blob=True)
    with pytest.raises(ValueError, match="release_artifact_digest_mismatch"):
        verify_release_package(metadata, trust, tmp_path / "repo")


def test_rejects_unsigned_change_to_artifact_paths(tmp_path: Path) -> None:
    metadata, trust, _ = _package(tmp_path)
    repo = tmp_path / "repo"
    paths = json.loads((trust / "artifact_paths.json").read_text())
    paths["protocol"], paths["freeze"] = paths["freeze"], paths["protocol"]
    (trust / "artifact_paths.json").write_bytes(canonical_json(paths))
    with pytest.raises(ValueError, match="release_artifact_paths_digest_mismatch"):
        verify_release_package(metadata, trust, repo)


@pytest.mark.parametrize(
    "first_role,second_role,error",
    [("custodian", "methodology_owner", "independent_reviewer"), ("supervisor", "project_owner", "independent_owner")],
)
def test_rejects_shared_keys_across_roles(tmp_path: Path, first_role: str, second_role: str, error: str) -> None:
    metadata, trust, _ = _package(tmp_path)
    second = trust / f"{second_role}.trust"
    identity = second.read_text().split()[0]
    key = (trust / f"{first_role}.trust").read_text().split(maxsplit=1)[1]
    second.write_text(f"{identity} {key}")
    with pytest.raises(ValueError, match=error):
        verify_release_package(metadata, trust, tmp_path / "repo")


def test_rejects_replayed_custodian_signature(tmp_path: Path) -> None:
    metadata, trust_root, _ = _package(tmp_path)
    (tmp_path / "P.custodian.sig").write_bytes((tmp_path / "U.custodian.sig").read_bytes())
    with pytest.raises(ValueError, match="release_signature_invalid"):
        verify_release_package(metadata, trust_root, tmp_path / "repo")


def test_w5_release_package_accepts_three_reviewers_and_two_later_owner_authorizations(tmp_path: Path) -> None:
    metadata, trust_root, _ = _package(tmp_path)
    result = verify_release_package(metadata, trust_root, tmp_path / "repo")
    assert [item.suite for item in result] == ["P", "U"]
    assert all(item.package_sha256 for item in result)


@pytest.mark.parametrize("section,field", [("reviewers", "signed_at"), ("owner_authorizations", "authorized_at")])
def test_dates_are_authenticated(tmp_path: Path, section: str, field: str) -> None:
    metadata, trust_root, _ = _package(tmp_path)
    value = json.loads(metadata.read_text())
    row = value[section][0]
    row[field] = (datetime.fromisoformat(row[field]) - timedelta(seconds=15)).isoformat()
    metadata.write_bytes(canonical_json(value))
    with pytest.raises(ValueError, match="signature_invalid"):
        verify_release_package(metadata, trust_root, tmp_path / "repo")


def test_distinct_review_roles_require_distinct_public_keys(tmp_path: Path) -> None:
    metadata, trust_root, _ = _package(tmp_path)
    line = (trust_root / "methodology_owner.trust").read_text().split(maxsplit=1)[1]
    (trust_root / "project_lead.trust").write_text("review-b " + line)
    with pytest.raises(ValueError, match="independent_reviewer_keys_required"):
        verify_release_package(metadata, trust_root, tmp_path / "repo")


@pytest.mark.parametrize("contents", ["# no signer\n", ""])
def test_rejects_empty_trust_file_as_a_controlled_verification_error(tmp_path: Path, contents: str) -> None:
    metadata, trust_root, _ = _package(tmp_path)
    (trust_root / "custodian.trust").write_text(contents)
    with pytest.raises(ValueError, match="pinned_trust_identity_mismatch"):
        verify_release_package(metadata, trust_root, tmp_path / "repo")


def test_rejects_missing_trust_file_as_a_controlled_verification_error(tmp_path: Path) -> None:
    metadata, trust_root, _ = _package(tmp_path)
    (trust_root / "custodian.trust").unlink()
    with pytest.raises(ValueError, match="pinned_trust_file_unavailable"):
        verify_release_package(metadata, trust_root, tmp_path / "repo")


def test_w5_release_package_rejects_tampered_metadata(tmp_path: Path) -> None:
    metadata, trust_root, _ = _package(tmp_path)
    value = json.loads(metadata.read_text())
    value["payload"]["provider"] = "tampered"
    metadata.write_bytes(canonical_json(value))
    with pytest.raises(ValueError, match="digest_mismatch"):
        verify_release_package(metadata, trust_root, tmp_path / "repo")


def test_w5_release_package_rejects_duplicate_reviewer_identity(tmp_path: Path) -> None:
    metadata, trust_root, _ = _package(tmp_path)
    value = json.loads(metadata.read_text())
    value["reviewers"][1]["identity"] = value["reviewers"][0]["identity"]
    metadata.write_bytes(canonical_json(value))
    with pytest.raises(ValueError, match="duplicate_reviewer_identity"):
        verify_release_package(metadata, trust_root, tmp_path / "repo")


@pytest.mark.parametrize("file", ["dependency.py", "new_dependency.py", "ignored.py"])
def test_clean_execution_checkout_includes_dependencies(tmp_path: Path, file: str) -> None:
    metadata, trust, _ = _package(tmp_path)
    repo = tmp_path / "repo"
    (repo / file).write_text("answer = 2\n")
    with pytest.raises(ValueError, match="release_checkout_not_clean"):
        verify_release_package(metadata, trust, repo)


@pytest.mark.parametrize("field", ["publisher_login", "scorer_login"])
def test_suite_roles_are_isolated(tmp_path: Path, field: str) -> None:
    _, _, payload = _package(tmp_path)
    data = payload.model_dump(mode="json")
    data["suites"][1][field] = data["suites"][0][field]
    with pytest.raises(ValueError, match="publisher_and_scorer_must_differ"):
        ReleasePayload.model_validate_json(canonical_json(data))


def test_unreconciled_split_gate_blocks_enrollment(tmp_path: Path) -> None:
    metadata, trust, _ = _package(tmp_path)
    (trust / "P.split_gate.json").write_bytes((trust / "U.split_gate.json").read_bytes())
    with pytest.raises(ValueError, match="split_gate_evidence_mismatch"):
        verify_release_package(metadata, trust, tmp_path / "repo")


def test_signer_command_emits_verifiable_statements(
    tmp_path: Path, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    metadata, trust, payload = _package(tmp_path)
    package = json.loads(metadata.read_bytes())
    payload_path = tmp_path / "payload.json"
    payload_path.write_text(payload.model_dump_json())
    release_statement([str(payload_path), "digest"])
    assert capsysbinary.readouterr().out.decode().strip() == package["package_sha256"]
    statements = [
        (["custodian", s.suite], s.custody.identity, "custodian.trust", f"{s.suite}.custodian.sig")
        for s in payload.suites
    ]
    for kind, entries in (("review", package["reviewers"]), ("authorize", package["owner_authorizations"])):
        for entry in entries:
            source = tmp_path / (entry["signature_path"] + ".json")
            source.write_text(json.dumps(entry))
            statements.append(([kind, str(source)], entry["identity"], entry["trust_path"], entry["signature_path"]))
    for args, identity, trust_name, sig in statements:
        release_statement([str(payload_path), *args])
        subprocess.run(
            [
                "ssh-keygen",
                "-Y",
                "verify",
                "-f",
                str(trust / trust_name),
                "-I",
                identity,
                "-n",
                "chronamind-w5-release",
                "-s",
                str(metadata.parent / sig),
            ],
            input=capsysbinary.readouterr().out,
            check=True,
            capture_output=True,
        )

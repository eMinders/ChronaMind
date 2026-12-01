"""Offline W5 release-package verification with ephemeral SSH identities."""

import json
import subprocess
from datetime import UTC, datetime, timedelta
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
    verify_release_package,
)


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


def _package(root: Path) -> tuple[Path, Path, ReleasePayload]:
    now = datetime.now(UTC).replace(microsecond=0)
    payload = ReleasePayload.model_validate_json(
        canonical_json(
            {
                "protocol": {"tag": "w5-protocol-1", "sha256": "1" * 64},
                "freeze": {"tag": "w5-freeze-1", "sha256": "2" * 64},
                "config": {"tag": "w5-config-1", "sha256": "3" * 64},
                "scorer": {"tag": "w5-scorer-1", "sha256": "4" * 64},
                "immutable_revision": "a" * 40,
                "provider": "pinned-provider",
                "endpoints": ["https://provider.example/v1"],
                "custody_authority": "https://custody.example/",
                "suites": [
                    {
                        "suite": "P",
                        "edition": "own_P-1",
                        "public_sha256": "5" * 64,
                        "sealed_sha256": "6" * 64,
                        "grid_count": 4,
                        "grid_sha256": "7" * 64,
                        "publisher_login": "publisher_p",
                        "scorer_login": "scorer_p",
                        "window": {"opens_at": now.isoformat(), "closes_at": (now + timedelta(hours=2)).isoformat()},
                    },
                    {
                        "suite": "U",
                        "edition": "own_U-1",
                        "public_sha256": "8" * 64,
                        "sealed_sha256": "9" * 64,
                        "grid_count": 4,
                        "grid_sha256": "a" * 64,
                        "publisher_login": "publisher_u",
                        "scorer_login": "scorer_u",
                        "window": {"opens_at": now.isoformat(), "closes_at": (now + timedelta(hours=2)).isoformat()},
                    },
                ],
            }
        )
    )
    trust_root = root / "trust"
    trust_root.mkdir()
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
                "schema_version": 1,
                "package_sha256": package_digest,
                "payload": payload.model_dump(mode="json"),
                "reviewers": reviewer_rows,
                "owner_authorizations": owner_rows,
            }
        )
    )
    return metadata, trust_root, payload


def test_w5_release_package_accepts_three_reviewers_and_two_later_owner_authorizations(tmp_path: Path) -> None:
    metadata, trust_root, _ = _package(tmp_path)
    result = verify_release_package(metadata, trust_root)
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
        verify_release_package(metadata, trust_root)


def test_distinct_review_roles_require_distinct_public_keys(tmp_path: Path) -> None:
    metadata, trust_root, _ = _package(tmp_path)
    line = (trust_root / "methodology_owner.trust").read_text().split(maxsplit=1)[1]
    (trust_root / "project_lead.trust").write_text("review-b " + line)
    with pytest.raises(ValueError, match="independent_reviewer_keys_required"):
        verify_release_package(metadata, trust_root)


def test_w5_release_package_rejects_tampered_metadata(tmp_path: Path) -> None:
    metadata, trust_root, _ = _package(tmp_path)
    value = json.loads(metadata.read_text())
    value["payload"]["provider"] = "tampered"
    metadata.write_bytes(canonical_json(value))
    with pytest.raises(ValueError, match="digest_mismatch"):
        verify_release_package(metadata, trust_root)


def test_w5_release_package_rejects_duplicate_reviewer_identity(tmp_path: Path) -> None:
    metadata, trust_root, _ = _package(tmp_path)
    value = json.loads(metadata.read_text())
    value["reviewers"][1]["identity"] = value["reviewers"][0]["identity"]
    metadata.write_bytes(canonical_json(value))
    with pytest.raises(ValueError, match="duplicate_reviewer_identity"):
        verify_release_package(metadata, trust_root)

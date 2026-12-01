"""Offline W5 release-package verification with ephemeral SSH identities."""

import json
import subprocess
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest

from evaluation.harness.config import canonical_json
from evaluation.pilot.w5_release_package import (
    ReleasePayload,
    _canonical_payload,
    _owner_bytes,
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
    payload = ReleasePayload.model_validate(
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
    trust_root = root / "trust"
    trust_root.mkdir()
    reviewer_rows = []
    reviewers = []
    roles = ("methodology_owner", "project_lead", "supervisor")
    names = ("review-a", "review-b", "review-c")
    for role, name in zip(roles, names, strict=True):
        identity, private = _key(trust_root, name)
        reviewers.append((identity, private))
        reviewer_rows.append(
            {
                "role": role,
                "identity": identity,
                "trust_path": f"{name}.trust",
                "signature_path": f"{name}.sig",
                "signed_at": (now - timedelta(hours=2)).isoformat(),
            }
        )
    owner_rows = []
    owners = []
    for suite, name in (("P", "owner-p"), ("U", "owner-u")):
        identity, private = _key(trust_root, name)
        owners.append((identity, private))
        owner_rows.append(
            {
                "suite": suite,
                "identity": identity,
                "trust_path": f"{name}.trust",
                "signature_path": f"{name}.sig",
                "authorized_at": (now - timedelta(hours=1)).isoformat(),
                "operator_login": f"operator_{suite.lower()}",
            }
        )
    package_digest = sha256(_canonical_payload(payload)).hexdigest()
    for row, (_, private) in zip(reviewer_rows, reviewers, strict=True):
        _sign(_canonical_payload(payload), private, trust_root / row["signature_path"])
    for row, (_, private) in zip(owner_rows, owners, strict=True):
        _sign(_owner_bytes(payload, type("Auth", (), row)()), private, trust_root / row["signature_path"])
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

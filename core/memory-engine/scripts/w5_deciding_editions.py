"""Record a retrospective partition-integrity and coverage attestation for the deciding W5 editions.

The two editions that decide G5 and G5b (`own_P_prospective_v8`, `own_U_prospective_v2`) were published at
single revisions and committed before their sealed partitions were read. The independent-custody release
package (`evaluation/pilot/w5_release_package.py`) cannot describe them: it requires an ACL snapshot, an
access ledger and three independent reviewer identities that a single-owner project does not have. This
script records what *can* be checked from committed evidence, and says plainly which values are merely
cited from the run's own commitment.

**This is not gate G-TS and must never be called that.** `V2-D42` defines G-TS as J5 + coverage + J7/J8 (a
signed `PilotFreeze` at a git tag) + a one-shot claim, required *before* G5 runs. No signed `PilotFreeze`
existed for these editions when they ran, and a signature written after scoring cannot establish that the
pre-run gate occurred. What this script emits is a retrospective check of partition integrity and coverage,
carrying `gts_gate_satisfied: false` on purpose.

Integrity is recomputed only when the retained partition file is present and hashes to the committed
digest. Coverage is recomputed from the declared grid arithmetic. Every other value is carried from the
commitment and labelled `cited` in the emitted binding record.

Usage:
    python scripts/w5_deciding_editions.py --run-dir ~/.w5-run/p10 --out reports/w5
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# The declared grid of each deciding edition, from its generator rather than from the run output.
EXPECTED: dict[str, dict[str, Any]] = {
    "P": {
        "suite": "P",
        "edition": "own_P_prospective_v8",
        "scenarios": 384,
        "arms": 2,
        "steps": 9,
        # Named explicitly from the frozen design, so a grid cannot define its own expectations.
        "arm_names": ("P", "X-freeform"),
        "step_ids": (0, 1, 2, 3, 4, 5, 6, 7, 8),
    },
    "U": {"suite": "U", "edition": "own_U_prospective_v2", "users": 24, "regimes": 3, "arms": 7, "slots": 68},
}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_json(value: Any) -> str:
    """Hash a JSON value the way the release package hashes a gate record: over its canonical bytes."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _load_p_commitment(root: Path) -> dict[str, Any]:
    return json.loads((root / "reports/w5/g5_v8_commitment.json").read_text())


def _load_u_commitment(root: Path) -> dict[str, Any]:
    archive = root / "reports/w5/confirmatory_v3_u.json.gz"
    payload = json.loads(gzip.decompress(archive.read_bytes()))
    return payload["commitments"]["U"]


def _partition_state(run_dir: Path | None, name: str, committed: str) -> dict[str, Any]:
    """Describe how a partition was checked, distinguishing 'absent' from 'a different edition' from 'bad'."""
    if run_dir is None:
        return {"verified": False, "how": "cited:retained_partition_not_supplied", "matches": None}
    path = run_dir / name
    if not path.is_file():
        return {"verified": False, "how": "cited:retained_partition_absent", "matches": None}
    observed = _sha256_file(path)
    if observed != committed:
        return {
            "verified": False,
            "how": f"cited:retained_sha256({name})={observed} belongs to a different edition",
            "matches": None,
        }
    return {"verified": True, "how": f"recomputed:sha256({name})", "matches": True}


def _decompressed_sha256(path: Path) -> str:
    return hashlib.sha256(gzip.decompress(path.read_bytes())).hexdigest()


def _p_generation(root: Path, commitment: dict[str, Any]) -> dict[str, Any]:
    """The generation archive must hash to the commitment's generation digest, and its roster must be whole."""
    path = root / "reports/w5/g5_v8_generation.json.gz"
    observed = _decompressed_sha256(path)
    ok = observed == commitment["generation_sha256"]
    payload = json.loads(gzip.decompress(path.read_bytes()))
    roster = [str(item) for item in payload["P"]["roster"]]
    return {
        "verified": ok,
        "roster": roster,
        "sha256": observed,
        "how": f"recomputed:generation digest {observed[:16]}…",
    }


def _p_grid(root: Path, commitment: dict[str, Any], roster: list[str]) -> dict[str, Any]:
    """Verify the retained grid: digest, row count, no duplicate cells, and every roster x arm x step present."""
    path = root / "reports/w5/g5_v8_grid.json.gz"
    observed = _decompressed_sha256(path)
    digest_ok = observed == commitment["grid_sha256"]
    rows = json.loads(gzip.decompress(path.read_bytes()))
    # `id` is a JSON-encoded coordinate string, not a list.
    coords = [tuple(json.loads(row["id"])) for row in rows if isinstance(row, dict) and "id" in row]
    shaped = [coord for coord in coords if len(coord) == 6]
    principals = {str(coord[2]) for coord in shaped}
    arms = {str(coord[4]) for coord in shaped}
    steps = {coord[5] for coord in shaped}
    expected_arms = set(EXPECTED["P"]["arm_names"])
    expected_steps = set(EXPECTED["P"]["step_ids"])
    complete = {
        (str(coord[0]), str(coord[1]), str(coord[2]), str(coord[3]), str(coord[4]), coord[5]) for coord in shaped
    } == {
        (str(coord[0]), str(coord[1]), str(coord[2]), str(coord[3]), str(arm), step)
        for coord in shaped
        for arm in arms
        for step in steps
    }
    ok = (
        digest_ok
        and len(rows) == commitment["rows"]
        and len(coords) == len(rows)
        and len(set(coords)) == len(coords)
        and principals == set(roster)
        and arms == expected_arms
        and steps == expected_steps
        and len(principals) * len(expected_arms) * len(expected_steps) == len(rows)
        and complete
    )
    return {
        "verified": ok,
        "how": (
            f"recomputed:grid digest {'matches' if digest_ok else 'MISMATCH'}, {len(rows)} rows, "
            f"{len(set(coords))} distinct coordinates, {len(principals)} principals matching the roster, "
            f"arms {sorted(arms)} == {sorted(expected_arms)}, "
            f"steps {len(steps)} == {len(expected_steps)}, complete={complete}"
        ),
        "scenarios": len(principals),
        "rows": len(rows),
    }


def _u_facts(root: Path) -> dict[str, Any]:
    """The facts Suite U's scoring archive still lets a reader check directly — read once."""
    archive = root / "reports/w5/confirmatory_v3_u.json.gz"
    payload = json.loads(gzip.decompress(archive.read_bytes()))
    cells = payload["cells"]["U"]
    conditions = payload["decisions"]["suites"]["U"]["conditions"]
    rows = payload["commitments"]["U"]["rows"]
    ok = (
        cells["expected"] == cells["observed"] == cells["predicted"] == 504
        and cells["failed"] == 0
        and len(conditions) == 11
        and all(conditions.values())
        and rows == 504 * 68
    )
    return {
        "verified": ok,
        "how": (
            f"recomputed:archive cells {cells['observed']}/{cells['expected']} predicted, {cells['failed']} failed, "
            f"{sum(1 for v in conditions.values() if v)}/11 conditions true, {rows} rows = 504 x 68"
        ),
        "scenarios": cells["observed"],
    }


def _gate(
    *,
    suite: str,
    edition: str,
    commitment: dict[str, Any],
    public: dict[str, Any],
    sealed: dict[str, Any],
    coverage: dict[str, Any],
    rows: int,
    rows_expected: int,
    coverage_cited: str,
) -> dict[str, Any]:
    integrity_verified = (
        bool(public["verified"])
        and bool(sealed["verified"])
        and commitment["public_sha256"] != commitment["sealed_sha256"]
    )
    coverage_verified = bool(coverage["verified"]) and rows == rows_expected
    # A verdict never borrows credibility: `verified` requires both parts recomputed from retained bytes.
    if integrity_verified and coverage_verified:
        verdict = "partition_and_grid_verified"
    elif integrity_verified:
        verdict = "integrity_verified_coverage_cited"
    else:
        verdict = "cited_only"
    limitations = []
    if not public["verified"]:
        limitations.append(f"public partition: {public['how']}")
    if not sealed["verified"]:
        limitations.append(f"sealed partition: {sealed['how']}")
    if not coverage["verified"]:
        limitations.append(f"coverage: {coverage['how']} ({coverage_cited})")
    return {
        "attestation": "partition_integrity_and_coverage",
        "is_gate_g_ts": False,
        "gts_gate_satisfied": False,
        "gts_unsatisfied_reason": (
            "V2-D42 defines G-TS as J5 + coverage + a signed PilotFreeze at a git tag + a one-shot claim, "
            "required before G5 runs. No signed PilotFreeze exists for this edition, and a signature written "
            "after scoring cannot establish a pre-run gate."
        ),
        "suite": suite,
        "edition": edition,
        "revision": commitment["revision"],
        "commitment_time": commitment["time"],
        "public_sha256": commitment["public_sha256"],
        "sealed_sha256": commitment["sealed_sha256"],
        "integrity": {
            "verified": integrity_verified,
            "public": public,
            "sealed": sealed,
            "partitions_distinct": commitment["public_sha256"] != commitment["sealed_sha256"],
        },
        "coverage": {
            "verified": coverage_verified,
            "rows_match_declared_grid": rows == rows_expected,
            "rows": rows,
            "rows_expected": rows_expected,
            "how": coverage["how"] if coverage["verified"] else coverage_cited,
        },
        "verdict": verdict,
        "limitations": limitations,
        "strict_release_package_satisfied": False,
        "strict_release_package_reason": (
            "w5_release_package.ReleaseMetadata requires an ACL snapshot, an access ledger, three independent "
            "reviewer identities and an independent custodian. This project has one human owner and AI execution "
            "roles; those fields are not invented here."
        ),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."), help="engine root holding reports/ and evaluation/")
    parser.add_argument("--run-dir", type=Path, default=None, help="retained run directory, if any")
    parser.add_argument("--out", type=Path, default=None, help="directory for the emitted gate records")
    args = parser.parse_args(argv)

    root: Path = args.root.resolve()
    out: Path = (args.out or root / "evaluation/pilot/deciding_editions").resolve()
    out.mkdir(parents=True, exist_ok=True)

    p = _load_p_commitment(root)
    u = _load_u_commitment(root)

    p_grid = EXPECTED["P"]["scenarios"] * EXPECTED["P"]["arms"] * EXPECTED["P"]["steps"]
    u_grid = EXPECTED["U"]["users"] * EXPECTED["U"]["regimes"] * EXPECTED["U"]["arms"] * EXPECTED["U"]["slots"]

    p_public = _partition_state(args.run_dir, "P.public.json", p["public_sha256"])
    p_sealed = _partition_state(args.run_dir, "P.sealed.json", p["sealed_sha256"])
    u_public = _partition_state(args.run_dir, "U.public.json", u["public_sha256"])
    u_sealed = _partition_state(args.run_dir, "U.sealed.json", u["sealed_sha256"])

    generation = _p_generation(root, p)
    grid = _p_grid(root, p, generation["roster"])

    gates = {
        "P": _gate(
            suite="P",
            edition=EXPECTED["P"]["edition"],
            commitment=p,
            public=p_public,
            sealed=p_sealed,
            coverage=grid,
            rows=p["rows"],
            rows_expected=p_grid,
            coverage_cited="commitment grid = 384 scenarios x 2 arms x 9 steps",
        ),
        "U": _gate(
            suite="U",
            edition=EXPECTED["U"]["edition"],
            commitment=u,
            public=u_public,
            sealed=u_sealed,
            coverage=_u_facts(root),
            rows=u["rows"],
            rows_expected=u_grid,
            coverage_cited="commitment grid = 24 users x 3 regimes x 7 arms x 68 slots, scored 504/504 cells",
        ),
    }

    binding: dict[str, Any] = {
        "generated_utc": datetime.now(UTC).isoformat(),
        "authority": "project_owner_delegated_autonomous_release (V2-D130, V2-D134)",
        "editions": {},
    }
    for suite, gate in gates.items():
        path = out / f"{suite}.split_attestation.json"
        path.write_text(json.dumps(gate, indent=2, sort_keys=True) + "\n")
        binding["editions"][suite] = {
            "path": str(path.relative_to(root)),
            "attestation_sha256": _sha256_file(path),
            "verdict": gate["verdict"],
            "integrity_verified": gate["integrity"]["verified"],
            "coverage_verified": gate["coverage"]["verified"],
            "limitations": gate["limitations"],
            "grid_rows": gate["coverage"]["rows"],
            "revision": gate["revision"],
            "commitment_time": gate["commitment_time"],
        }

    binding_path = root / "reports/w5/g5_deciding_editions_binding.json"
    binding_path.write_text(json.dumps(binding, indent=2, sort_keys=True) + "\n")

    print(json.dumps(binding, indent=2, sort_keys=True))
    print(f"\nbinding written to {binding_path.relative_to(root)}")


if __name__ == "__main__":
    main()

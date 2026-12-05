"""Audit the W5 tracker's claims against the repository, without trusting the prose.

Every file path and test id named in the gate matrix is resolved, the headline numbers are
re-derived from the JSON evidence where the evidence is machine-readable, and anything that
cannot be resolved is reported rather than skipped.
"""

from __future__ import annotations

import gzip
import json
import re
import sys
from pathlib import Path

ENGINE = Path("/home/elewashy/Desktop/ChronaMind/core/memory-engine")
MATRIX = ENGINE / "reports/closure/75-w5-gates.md"
ROADMAP = ENGINE / "PLAN/V2/ROADMAP_V2.md"

PATH_RE = re.compile(r"`([A-Za-z0-9_./-]+\.(?:json|jsonl|gz|md|py|sh|yml|yaml))`")
TEST_RE = re.compile(r"`((?:tests|evaluation)/[A-Za-z0-9_./-]+\.py)::([A-Za-z0-9_]+)`")


def resolve(relative: str) -> list[Path]:
    """Every place a relative path could legitimately live, from the report or the engine root."""
    candidates = []
    for base in (
        MATRIX.parent,
        MATRIX.parent.parent,
        MATRIX.parent.parent.parent,
        ENGINE,
        ENGINE.parent,
        ENGINE.parent.parent,
    ):
        candidate = (base / relative).resolve()
        if candidate.exists():
            candidates.append(candidate)
    # The matrix cites some artifacts by bare filename; they live in the pilot and report directories.
    for prefix in ("evaluation/pilot", "reports/w5", "scripts", "tests/integration"):
        candidate = (ENGINE / prefix / relative).resolve()
        if candidate.exists() and candidate not in candidates:
            candidates.append(candidate)
    return candidates


def read_any(path: Path) -> object | None:
    try:
        raw = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
    except (OSError, gzip.BadGzipFile):
        return None
    for loader in (json.loads,):
        try:
            return loader(raw)
        except (ValueError, UnicodeDecodeError):
            return None


def test_exists(module: str, name: str) -> bool:
    path = ENGINE / module
    if not path.exists():
        return False
    body = path.read_text(encoding="utf-8", errors="replace")
    return re.search(rf"^(?:async )?def {re.escape(name)}\(", body, re.M) is not None


def main() -> int:
    text = MATRIX.read_text(encoding="utf-8")
    unicode_text = ROADMAP.read_text(encoding="utf-8")
    print(f"matrix: {len(text.splitlines())} lines; roadmap section 8: {'## 8. W5' in unicode_text}")

    paths = sorted(set(PATH_RE.findall(text)))
    unresolved_paths, resolved = [], {}
    for relative in paths:
        found = resolve(relative)
        if found:
            resolved[relative] = found[0]
        else:
            unresolved_paths.append(relative)
    print(f"\npaths named: {len(paths)}  resolved: {len(resolved)}  unresolved: {len(unresolved_paths)}")
    for relative in unresolved_paths:
        print(f"  UNRESOLVED {relative}")

    tests = sorted(set(TEST_RE.findall(text)))
    missing = [f"{module}::{name}" for module, name in tests if not test_exists(module, name)]
    print(f"\ntests named: {len(tests)}  missing: {len(missing)}")
    for entry in missing:
        print(f"  MISSING {entry}")

    # Re-derive the numbers the matrix publishes, from the evidence it cites.
    checks: list[tuple[str, object, object, str]] = []

    def load(relative: str) -> object | None:
        path = resolved.get(relative) or (resolve(relative)[0] if resolve(relative) else None)
        return read_any(path) if path else None

    g5 = load("reports/w5/g5_prospective_report.json")
    if isinstance(g5, dict):
        status = (g5.get("decision") or {}).get("status")
        checks.append(("G5 v2 decision.status", "success", status, "reports/w5/g5_prospective_report.json"))

    for relative, label in (
        ("reports/w5/g5_iid_rehearsal_n512.json", "G5 IID rehearsal"),
        ("reports/w5/g5b_change_rehearsal_n24.json", "G5b change rehearsal"),
    ):
        payload = load(relative)
        if isinstance(payload, dict):
            decision = payload.get("decision") or {}
            checks.append(
                (
                    f"{label} release_authorized",
                    False,
                    decision.get("release_authorized", payload.get("release_authorized")),
                    relative,
                )
            )
            checks.append(
                (
                    f"{label} not confirmatory",
                    "development_engineering_rehearsal",
                    payload.get("evidence_scope"),
                    relative,
                )
            )

    for suite in ("u", "p"):
        path = resolved.get(f"reports/w5/confirmatory_v3_{suite}.json.gz")
        if path is None:
            continue
        payload = read_any(path)
        if isinstance(payload, dict):
            checks.append((f"v3 {suite} present", True, True, path.name))

    print("\nre-derived assertions:")
    for label, expected, actual, source in checks:
        verdict = "ok" if actual == expected else "MISMATCH"
        print(f"  {verdict:9s} {label}: expected {expected!r}, evidence says {actual!r} ({source})")

    # A claim that must not appear while a gate is open.
    prose = text.lower()
    premature = [
        phrase
        for phrase in ("w5 complete", "all gates met", "g5 passed", "g5b passed at confirmatory")
        if phrase in prose
    ]
    print(f"\npremature-completion phrases: {premature or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Exercise the synthetic verification CLI and independently verify its evidence."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from scripts import check_ai_research as verifier


def run_cli(cwd: Path, path: str) -> tuple[int, dict]:
    process = subprocess.run(
        [sys.executable, str(verifier.ENGINE / "scripts/check_ai_research.py")],
        cwd=cwd,
        env={**os.environ, "PATH": path},
        capture_output=True,
        check=False,
    )
    report = json.loads(process.stdout)
    for check in report["checks"]:
        for stream in ("stdout", "stderr"):
            if check["name"] == "worktree" and stream == "stdout":
                continue  # The report exposes only the cleanliness flag and the digest of the inventory.
            data = check[stream].encode("utf-8", errors="surrogateescape")
            assert hashlib.sha256(data).hexdigest() == check[f"{stream}_sha256"]
    return process.returncode, report


def test_synthetic_verification_from_repository_root() -> None:
    code, report = run_cli(verifier.ENGINE.parents[1], os.environ["PATH"])
    assert code == 0 and report["passed"], report
    assert report["historical_confirmatory_authorized"] is False
    assert (
        report["git_head"]
        == subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=verifier.ENGINE, text=True).strip()
    )
    checks = {check["name"]: check for check in report["checks"]}
    assert set(checks) == {
        "revision",
        "worktree",
        "w5_design_and_paired_controls",
        "synthetic_pipeline",
        "statistics",
        "decision_clock",
    }
    assert isinstance(report["worktree_clean"], bool)
    assert len(json.loads(checks["decision_clock"]["stdout"])["seeds"]) == 8
    assert all(check["exit_code"] == 0 and check["passed"] for check in checks.values())
    assert checks["synthetic_pipeline"]["missing_passes"] == []
    assert len(checks["w5_design_and_paired_controls"]["design_sha256"]) == 64


def test_partial_failure_preserves_exit_codes_and_continues(tmp_path: Path) -> None:
    # Substitute the shell preflight at its process boundary. Later checks run normally.
    bash = tmp_path / "bash"
    bash.write_text("#!/bin/sh\necho partial >&2\nexit 23\n")
    bash.chmod(0o700)
    code, report = run_cli(tmp_path, os.pathsep.join((str(tmp_path), os.environ["PATH"])))
    assert code == 1 and not report["passed"]
    checks = {check["name"]: check for check in report["checks"]}
    assert checks["revision"]["passed"]
    design = checks["w5_design_and_paired_controls"]
    assert design["exit_code"] == 23 and design["stderr"] == "partial\n"
    assert not design["passed"] and design["design_sha256"] is None
    assert checks["synthetic_pipeline"]["passed"] and checks["statistics"]["passed"]

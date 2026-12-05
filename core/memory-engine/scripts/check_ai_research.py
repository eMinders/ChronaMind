"""Run offline synthetic research checks. Invoke with python scripts/check_ai_research.py."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ENGINE = Path(__file__).resolve().parents[1]
PIPELINE = "evaluation/pilot/tests/test_w5_prospective_pipeline.py"
# Select synthetic nodes explicitly. Other tests in this module inspect historical artifacts or bind sockets.
CONTROLS = (
    "test_prospective_p_generator_is_deterministic_and_passes_checks",
    "test_p_draws_can_repeat_cells_and_clean_distractors_vary_within_ordinal_class",
    "test_prospective_u_generator_is_deterministic_and_complete",
    "test_synthetic_change_schedules_cover_eligible_transitions_without_scoring_quotas",
    "test_late_first_change_marks_only_previously_active_policy_stale",
    "test_scored_adaptation_uses_only_prior_public_turns[None]",
    "test_scored_adaptation_uses_only_prior_public_turns[fixed_schedule1]",
)


def execute(name: str, command: list[str], env: dict[str, str]) -> dict[str, Any]:
    record: dict[str, Any] = {"name": name, "command": command, "exit_code": None, "passed": False}
    try:
        result = subprocess.run(command, cwd=ENGINE, env=env, capture_output=True, check=False, timeout=180)
    except subprocess.TimeoutExpired:
        record["timed_out"] = True
        return record
    except OSError as exc:
        record["launch_error"] = str(exc)
        return record
    record.update(exit_code=result.returncode, passed=result.returncode == 0)
    for key, data in (("stdout", result.stdout), ("stderr", result.stderr)):
        record[key] = data.decode("utf-8", errors="surrogateescape")
        record[f"{key}_sha256"] = hashlib.sha256(data).hexdigest()
    return record


def verify() -> dict[str, Any]:
    python = ENGINE / ".venv/bin/python"
    interpreter = str(python) if python.is_file() else sys.executable
    env = {
        "PATH": os.pathsep.join((str(Path(interpreter).parent), os.environ.get("PATH", os.defpath))),
        "HOME": str(Path.home()),
        "UV_OFFLINE": "1",
        "UV_PYTHON_DOWNLOADS": "never",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "LC_ALL": "C.UTF-8",
    }
    revision = execute("revision", ["git", "rev-parse", "--verify", "HEAD^{commit}"], env)
    head = revision.get("stdout", "").strip()
    revision["passed"] &= bool(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head))
    nodes = [f"{PIPELINE}::{control}" for control in CONTROLS]
    pytest = [
        interpreter,
        "-I",
        "-m",
        "pytest",
        "--noconftest",
        "-c",
        "/dev/null",
        "--rootdir=.",
        "-p",
        "no:cacheprovider",
        "-o",
        f"pythonpath={ENGINE} {ENGINE / 'src'}",
        "-q",
        "-rA",
    ]
    status = execute("worktree", ["git", "status", "--porcelain", "--untracked-files=normal"], env)
    clean = not status.pop("stdout", "").strip() if status["passed"] else None
    design = execute("w5_design_and_paired_controls", ["bash", "scripts/check_pre_w6.sh"], env)
    # Pytest can exit successfully with skipped or xfailed tests.
    design["passed"] &= bool(re.search(r"^[1-9]\d* passed in [^\n]+$", design.get("stdout", ""), re.M))
    design_digest = re.search(r"^([0-9a-f]{64})  design\.json$", design.get("stdout", ""), re.M)
    design["design_sha256"] = design_digest[1] if design_digest else None
    design["passed"] &= design_digest is not None
    pipeline = execute("synthetic_pipeline", [*pytest, *nodes], env)
    passed = {
        line.removeprefix("PASSED ") for line in pipeline.get("stdout", "").splitlines() if line.startswith("PASSED ")
    }
    pipeline["missing_passes"] = sorted(set(nodes) - passed)
    pipeline["passed"] &= not pipeline["missing_passes"]
    statistics = execute("statistics", [interpreter, "-I", "scripts/check_statistics.py"], env)
    statistics["passed"] &= "ALL STATISTICS ASSERTIONS PASSED" in statistics.get("stdout", "").splitlines()
    experiment = execute("decision_clock", [interpreter, "-m", "evaluation.pilot.ai_decision_clock"], env)
    # Pin the reviewed descriptive experiment, including its adverse accuracy result.
    experiment["passed"] &= (
        experiment.get("stdout_sha256") == "836739f48d40d7d0fa5078ab19b6951f59bffe1151dc34bcde0b42ec8dd9657c"
    )
    checks = [revision, status, design, pipeline, statistics, experiment]
    return {
        "schema_version": 1,
        "scope": "AI-led synthetic research verification",
        "historical_confirmatory_authorized": False,
        "git_head": head if revision["passed"] else None,
        "worktree_clean": clean,
        "cwd": str(ENGINE),
        "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "checks": checks,
        "passed": all(check["passed"] for check in checks),
    }


if __name__ == "__main__":
    report = verify()
    print(json.dumps(report, sort_keys=True))
    sys.exit(0 if report["passed"] else 1)

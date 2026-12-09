"""Tests for ``scripts/plan_status.py``: live derived status and PLAN/ validation."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

ENGINE_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ENGINE_ROOT / "scripts" / "plan_status.py"


def _load_plan_status() -> ModuleType:
    spec = importlib.util.spec_from_file_location("cme_plan_status", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_collect_status_matches_executable_contracts() -> None:
    plan_status = _load_plan_status()
    status = plan_status.collect_status()
    assert status.api_operations == 33
    assert status.tier_b_operations == 19
    assert status.unwired_operations == ()
    assert status.schema_version >= 38
    assert status.invariants_by_status.get("ENFORCED", 0) >= 25
    assert "api" in status.source_packages and "schema" in status.source_packages


def test_validate_plan_passes_on_repository_plan() -> None:
    plan_status = _load_plan_status()
    assert plan_status.validate_plan() == []


def test_validate_plan_detects_broken_links_and_ownership_barriers(tmp_path: Path) -> None:
    plan_status = _load_plan_status()
    plan_dir = tmp_path / "PLAN" / "V2"
    plan_dir.mkdir(parents=True)
    doc = plan_dir / "SAMPLE.md"
    doc.write_text(
        "See [missing](NO_SUCH_FILE.md) and `DELETED_SPEC.md`.\n"
        "Only proceed after explicit Project Owner authorization.\n"
        "Assigned to Member 3.\n",
        encoding="utf-8",
    )
    problems = plan_status.validate_plan(plan_dir=tmp_path / "PLAN", engine_root=ENGINE_ROOT)
    assert any(p.startswith("broken_link:") and "NO_SUCH_FILE.md" in p for p in problems), problems
    assert any(p.startswith("broken_doc_ref:") and "DELETED_SPEC.md" in p for p in problems), problems
    assert any("project_owner_lock" in p for p in problems), problems
    assert any("numbered_member_role" in p for p in problems), problems


def test_plan_status_cli_json_and_check_modes() -> None:
    res_check = subprocess.run(
        [sys.executable, "scripts/plan_status.py", "--check"],
        cwd=ENGINE_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_check.returncode == 0, res_check.stdout + res_check.stderr
    assert "plan_status ok:" in res_check.stdout

    res_json = subprocess.run(
        [sys.executable, "scripts/plan_status.py", "--json"],
        cwd=ENGINE_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_json.returncode == 0, res_json.stderr
    payload = json.loads(res_json.stdout)
    assert payload["api_operations"] == 33
    assert payload["unwired_operations"] == []

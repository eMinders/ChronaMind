"""Controls for the development-only selector measurement artifact."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from evaluation.pilot import measurement


def test_committed_smoke_artifact_replays_and_keeps_all_real_decisions_blocked() -> None:
    path = Path(measurement.__file__).with_name("engineering_smoke.json")
    artifact = json.loads(path.read_bytes())
    assert json.loads(json.dumps(measurement.report())) == artifact
    assert artifact["evidence"] == "engineering smoke evidence only"
    assert artifact["real_pilot"]["status"] == "blocked"
    expected = {"D-09", "D-10", "D-11", "D-12", "D-13", "D-14", "D-21", "D-22"}
    assert set(artifact["selectors"]) == expected == set(artifact["real_pilot"]["required"])
    assert artifact["observations_sha256"] == measurement.digest(artifact["synthetic_observations"])
    assert artifact["config_sha256"] == measurement.digest(artifact["config"])
    assert measurement.report(43)["observations_sha256"] != artifact["observations_sha256"]


def test_measurement_reads_only_its_three_declared_sources_after_import() -> None:
    root = Path(measurement.__file__).resolve().parents[2]
    script = """
import sys
from pathlib import Path
from evaluation.pilot import measurement as m
allowed = {Path(module.__file__).resolve() for module in (m, m.rules, m.protocols)}
def audit(event, args):
    if event == 'open' and (Path(args[0]).resolve() not in allowed or args[1] != 'r'):
        raise AssertionError('unexpected file access')
    if event in ('os.listdir', 'os.scandir', 'socket.connect', 'subprocess.Popen'):
        raise AssertionError('unexpected external access')
sys.addaudithook(audit)
m.report(17)
"""
    subprocess.run(
        [sys.executable, "-c", script], cwd=root, env={**os.environ, "PYTHONPATH": str(root / "src")}, check=True
    )


def test_failed_graphiti_probe_removes_its_cost_and_failed_deletion_control_is_visible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = measurement.fixture(123)
    monkeypatch.setattr(measurement, "fixture", lambda seed: rows)
    before = measurement.report()["selectors"]
    rows[0]["b4_failure"] = True
    rows[0]["p_channels"][6] = True
    after = measurement.report()["selectors"]
    assert before["D-21"][0]["output"] is True
    assert after["D-21"][0]["output"] is False
    assert after["D-22"][0]["inputs"]["cost_per_history_usd"] < before["D-22"][0]["inputs"]["cost_per_history_usd"]
    assert before["D-13"][0]["output"]["pilot_passed"] is True
    assert after["D-13"][0]["output"]["pilot_passed"] is False

"""Reconcile the frozen grid without running PostgreSQL or any publisher."""

import json
import os
import subprocess
from pathlib import Path

from evaluation.pilot import ai_pg_stale as study


def observed(journal, identity, stale, denominator):
    metric = dict(
        numerator=stale, denominator=denominator, missing=0, value=stale / denominator if denominator else None
    )
    study.record(journal, dict(identity, status="observed", UM4=metric))


def read_report(capsys):
    summary, *cells = map(json.loads, capsys.readouterr().out.splitlines())
    assert len(cells) == 12
    return summary, cells


def test_report_replays_the_committed_direction_and_handles_different_user_denominators(tmp_path, capsys):
    journal = tmp_path / "cells"
    study.initialize(journal)
    for cell in study.planned_cells():
        stale = 2 if cell["regime"] == "change" and cell["policy"] == study.POLICIES[0] else 0
        observed(journal, cell, stale, 50)
    assert study.report(journal)
    summary, _ = read_report(capsys)
    assert summary["regimes"]["change"] == dict(mean_paired_difference="-1/25", direction="lower")
    assert (
        summary["regimes"]["consistent"]
        == summary["regimes"]["violation"]
        == dict(mean_paired_difference="0", direction="tied")
    )
    assert summary["direction_holds"] is True
    assert summary["every_regime_strictly_improves"] is False
    for cell in study.planned_cells():
        if cell["regime"] == "consistent" and cell["user"] == study.USERS[0] and cell["policy"] == study.POLICIES[1]:
            observed(journal, cell, 1, 3)
    assert study.report(journal)
    summary, _ = read_report(capsys)
    assert summary["regimes"]["consistent"] == dict(mean_paired_difference="1/6", direction="higher")
    assert summary["direction_holds"] is False
    observed(journal, next(study.planned_cells()), 0, 0)
    assert not study.report(journal)
    summary, _ = read_report(capsys)
    assert summary["regimes"]["consistent"]["direction"] == "inconclusive"
    assert summary["direction_holds"] is None


def test_undefined_interrupted_missing_and_unattempted_cells_remain_visible(tmp_path, capsys):
    journal = tmp_path / "cells"
    study.initialize(journal)
    first, second, third, fourth, *_ = study.planned_cells()
    observed(journal, first, 0, 0)
    study.record(journal, dict(second, status="pending", attempted=True))
    (journal / f"{third['user']}-{third['regime']}-{third['policy']}.json").unlink()
    study.record(journal, dict(fourth, status="failed", failure="TimeoutError"))
    for cell in study.planned_cells():
        if cell["regime"] == "change":
            observed(journal, cell, 0, 1)
    assert not study.report(journal)
    summary, cells = read_report(capsys)
    assert cells[0]["status"] == "observed" and cells[0]["UM4"]["value"] is None
    assert [c["failure"] for c in cells[1:4]] == ["interrupted", "missing_or_invalid_cell", "TimeoutError"]
    assert sum(c.get("failure") == "unattempted" for c in cells) == 4
    assert summary["regimes"]["change"]["direction"] == "tied"
    assert (
        summary["regimes"]["consistent"]["direction"] == summary["regimes"]["violation"]["direction"] == "inconclusive"
    )
    assert summary["direction_holds"] is summary["every_regime_strictly_improves"] is None


def test_wrapper_reports_the_grid_even_when_the_timed_command_never_starts(tmp_path):
    root = Path(__file__).resolve().parents[1]
    timeout = tmp_path / "timeout"
    timeout.write_text("#!/bin/sh\nexit 124\n")
    timeout.chmod(0o700)
    result = subprocess.run(
        ["bash", "scripts/run_ai_pg_stale.sh"],
        cwd=root,
        capture_output=True,
        text=True,
        env=dict(os.environ, TMPDIR=str(tmp_path), PATH=f"{tmp_path}:{os.environ['PATH']}"),
    )
    assert result.returncode == 124, result.stderr
    summary, *cells = map(json.loads, result.stdout.splitlines())
    assert summary["direction_holds"] is None
    assert len(cells) == 12 and all(cell["failure"] == "unattempted" for cell in cells)
    assert len(list(tmp_path.glob("ai-pg-stale.*/cells/*.json"))) == 12

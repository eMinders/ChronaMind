"""Offline controls for the frozen paired study's publication and reconciliation."""

import asyncio
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from evaluation.pilot import ai_pg_paired as paired
from evaluation.pilot.ai_pg_paired_report import report

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("mutation", [None, "trace_digest_mismatch", "input_mismatch", "undefined_exposure"])
def test_interrupted_publisher_preserves_and_checks_completed_observations(tmp_path, monkeypatch, mutation):
    output = tmp_path / "cells.jsonl"
    journal = paired.initialize("candidate", output)
    assert journal.stat().st_mode & 0o077 == 0
    assert len(json.loads((journal / "manifest").read_bytes())) == 12
    with pytest.raises(FileExistsError):
        paired.initialize("candidate", output)

    @asynccontextmanager
    async def database():
        yield [SimpleNamespace(database_url=SimpleNamespace(get_secret_value=lambda: "offline"))]

    async def register(*args):
        return "method"

    @asynccontextmanager
    async def world(db):
        yield (
            None,
            SimpleNamespace(resolver=SimpleNamespace(runtime=SimpleNamespace(role="runtime")), call=register),
            "schema",
        )

    async def execute(config, connection, package, case, arm, queues, closes_at):
        if case.noise != "consistent":
            raise KeyboardInterrupt
        rows = []
        for i in range(20):
            rows.extend(
                [
                    dict(action="silver", personalized=i == 0),
                    dict(action=None, personalized=False),
                    dict(precedents=None, personalized=False),
                ]
            )
        return [
            *rows,
            dict(
                snapshots=[dict(time_point=t, preferences={}) for t in (*range(20), *range(20, 80, 3))],
                dissent_targeted=False,
                lift_evidence=False,
            ),
            *([False] * 7),
        ]

    monkeypatch.setattr(paired, "DbTargets", SimpleNamespace)
    monkeypatch.setattr(paired, "engine_database", database)
    monkeypatch.setattr(paired, "world", world)
    monkeypatch.setattr(paired, "execute", execute)
    monkeypatch.setattr(paired.PublisherConfig, "model_validate", lambda config: config)
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(paired.observe("candidate", journal))
    (trace_file,) = journal.glob("*.trace")
    envelope = json.loads(trace_file.read_bytes())
    assert "correct" not in envelope and not output.exists()
    assert envelope["trace_sha256"] == sha256(envelope["trace"].encode()).hexdigest()
    with pytest.raises(FileExistsError):
        asyncio.run(paired.observe("candidate", journal))
    with paired.exclusive("candidate", journal), pytest.raises(BlockingIOError):
        paired.finalize("candidate", journal, output)
    if mutation == "trace_digest_mismatch":
        envelope["trace_sha256"] = "0" * 64
        trace_file.write_bytes(paired.canonical_json(envelope))
    elif mutation == "input_mismatch":
        trace_file.with_suffix(".attempt").write_bytes(b"{}")
    elif mutation == "undefined_exposure":
        trace = json.loads(envelope["trace"])
        trace["choices"][0]["personalized"] = False
        raw = paired.canonical_json(trace)
        envelope.update(trace=raw.decode(), trace_sha256=sha256(raw).hexdigest())
        trace_file.write_bytes(paired.canonical_json(envelope))
    assert not paired.finalize("candidate", journal, output)
    rows = [json.loads(line) for line in output.read_bytes().splitlines()]
    if mutation is None:
        assert rows[0]["um4"] == [0, 1] and rows[0]["trace_sha256"] == envelope["trace_sha256"]
    else:
        assert rows[0]["failure"] == mutation
    assert rows[1]["failure"] == "missing_interrupted"
    assert [r["failure"] for r in rows[2:]] == ["missing_unattempted"] * 10
    assert "Overall rule inconclusive." in report([output])
    with pytest.raises(FileExistsError):
        paired.finalize("candidate", journal, output)
    with pytest.raises(ValueError, match="batch_closed"):
        asyncio.run(paired.observe("candidate", journal))


def test_shell_finalizes_after_timeout_during_setup(tmp_path):
    output = tmp_path / "baseline.jsonl"
    timeout = tmp_path / "timeout"
    timeout.write_text("#!/bin/sh\nexit 124\n")
    timeout.chmod(0o700)
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}")
    run = subprocess.run(["bash", "scripts/run_ai_pg_paired.sh", "baseline", str(output)], cwd=ROOT, env=env)
    assert run.returncode == 124
    rows = [json.loads(line) for line in output.read_bytes().splitlines()]
    assert len(rows) == 24 and all(r["failure"] == "missing_unattempted" for r in rows)


def test_optimized_report_still_rejects_unmatched_inputs(tmp_path):
    rows = [
        dict(
            **cell,
            condition_sha256="0" * 64,
            observation_turns=[],
            scheduled=[20] * 3,
            personalized=[1, 0, 0],
            correct=[1, 0, 0],
            um4=[0, 1],
            change_form_phase={},
        )
        for batch in paired.BATCHES
        for cell in paired.planned(batch)
    ]
    rows[0]["condition_sha256"] = "1" * 64
    cells = tmp_path / "cells.jsonl"
    cells.write_text("\n".join(json.dumps(r) for r in rows))
    run = subprocess.run(
        [sys.executable, "-O", "-m", "evaluation.pilot.ai_pg_paired_report", str(cells)], cwd=ROOT, capture_output=True
    )
    assert run.returncode and b"unmatched_public_inputs" in run.stderr

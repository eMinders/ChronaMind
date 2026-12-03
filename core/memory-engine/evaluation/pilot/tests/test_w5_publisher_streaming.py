"""Synthetic W5 publication failures and observer-file isolation."""

import asyncio
import json
import stat
from datetime import UTC, datetime
from itertools import islice
from unittest.mock import Mock

import pytest

from evaluation.harness.config import canonical_json
from evaluation.pilot import w5_publisher as publisher
from evaluation.pilot.tests.test_w5_pattern_publisher import invented_case
from evaluation.pilot.tests.test_w5_publisher import config, public


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("suite", ["P", "U"])
def test_earlier_unit_reaches_custody_before_later_failure(tmp_path, monkeypatch, workers, suite):
    monkeypatch.setenv("W5_PUBLISHER_WORKERS", str(workers))
    monkeypatch.delenv("W5_OBSERVER_TRACE_DIR", raising=False)
    deadline = datetime.now(UTC)
    started = []

    async def first_or_fail(unit, first):
        started.append(unit)
        if unit != first:
            raise ValueError("invented_failure")
        await asyncio.sleep(0)  # Allow the later worker to fail first.

    if suite == "P":
        roster = ("first", "second", "third")
        cfg = Mock(edition="invented", roster=roster)
        cases = [dict(invented_case(), cluster=c) for c in roster]
        raw = canonical_json(dict(version=1, suite="P", edition=cfg.edition, scenarios=cases))

        async def pattern_adapter(cfg, database, package, case, *args):
            await first_or_fail(case.cluster, roster[0])
            return [list(range(9)) for _ in publisher.P_ARMS]

        monkeypatch.setattr(publisher, "execute_pattern", pattern_adapter)
        rows = publisher.pattern_predictions(raw, cfg, {}, "pkg", deadline, Mock(), "token", directory=tmp_path)
        expected = [[suite, cfg.edition, roster[0], "scenario", arm, i] for arm in publisher.P_ARMS for i in range(9)]
    else:
        cfg = config(tmp_path)

        async def user_adapter(cfg, database, package, case, arm, *args, **kwargs):
            await first_or_fail(arm, publisher.ARMS[0])
            return list(range(20, 88))

        monkeypatch.setattr(publisher, "execute", user_adapter)
        rows = publisher.predictions(canonical_json(public(cfg)), cfg, {}, "pkg", deadline, directory=tmp_path)
        expected = [
            [suite, cfg.edition, cfg.roster[0], publisher.NOISE[0], publisher.ARMS[0], i] for i in range(20, 88)
        ]

    received = list(islice(rows, len(expected)))
    assert [json.loads(row["id"]) for row in received] == expected
    assert [row["decision"] for row in received] == [slot[-1] for slot in expected]
    assert len(started) == workers
    with pytest.raises(ValueError, match="invented_failure"):
        next(rows)
    assert len(started) == 2


def test_close_cancels_and_drains_only_the_current_window(monkeypatch):
    monkeypatch.setenv("W5_PUBLISHER_WORKERS", "2")
    started = []
    finished = []

    async def run(i):
        started.append(i)
        try:
            if i:
                await asyncio.Event().wait()
            return i
        finally:
            finished.append(i)

    results = publisher._ordered_results(range(10), run)
    assert next(results) == (0, 0)
    results.close()
    assert started == finished == [0, 1]


def test_trace_permissions_exclusive_creation_and_link_refusal(tmp_path, monkeypatch):
    root = tmp_path / "traces"
    monkeypatch.setenv("W5_OBSERVER_TRACE_DIR", str(root))
    scoped = publisher._reserve_observer_trace_dir("pkg", "U")
    assert scoped is not None
    assert stat.S_IMODE(scoped.stat().st_mode) == 0o700

    def write(principal, value):
        publisher._write_observer_trace(
            principal, {"value": value}, edition="invented", package_sha256="pkg", suite="U"
        )

    write("one", 1)
    trace = scoped / "one.json"
    assert stat.S_IMODE(trace.stat().st_mode) == 0o600
    with pytest.raises(FileExistsError):
        write("one", 2)
    (scoped / "two.json").symlink_to(trace)
    with pytest.raises(FileExistsError):
        write("two", 2)
    assert json.loads(trace.read_bytes())["value"] == 1

    real_root = tmp_path / "moved"
    root.rename(real_root)
    root.symlink_to(real_root, target_is_directory=True)
    with pytest.raises(OSError):
        write("three", 3)
    with pytest.raises(OSError):
        publisher._reserve_observer_trace_dir("pkg", "P")
    assert not (real_root / "pkg-U" / "three.json").exists()
    assert not (real_root / "pkg-P").exists()

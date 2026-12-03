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
    scoped = root / "pkg-U"
    with publisher._reserve_observer_trace_dir("pkg", "U") as trace_dir:

        def write(principal, value):
            publisher._write_observer_trace(
                trace_dir, principal, {"value": value}, edition="invented", package_sha256="pkg"
            )

        assert stat.S_IMODE(scoped.stat().st_mode) == 0o700
        write("one", 1)
        trace = scoped / "one.json"
        assert stat.S_IMODE(trace.stat().st_mode) == 0o600
        with pytest.raises(ValueError, match="observer_trace_write_failed"):
            write("one", 2)
        (scoped / "two.json").symlink_to(trace)
        with pytest.raises(ValueError, match="observer_trace_write_failed"):
            write("two", 2)
        assert json.loads(trace.read_bytes())["value"] == 1

        scoped.chmod(0o750)
        with pytest.raises(ValueError, match="private_observer_trace_directory_required"):
            write("three", 3)
        scoped.chmod(0o700)
        real_root = tmp_path / "moved"
        root.rename(real_root)
        root.symlink_to(real_root, target_is_directory=True)
        with pytest.raises(ValueError, match="invalid_observer_trace_directory"):
            write("three", 3)
    with (
        pytest.raises(ValueError, match="invalid_observer_trace_directory"),
        publisher._reserve_observer_trace_dir("pkg", "P"),
    ):
        pytest.fail("linked trace root was accepted")
    assert not (real_root / "pkg-U" / "three.json").exists()
    assert not (real_root / "pkg-P").exists()


def test_trusted_ancestor_and_environment_retarget_cannot_redirect_trace(tmp_path, monkeypatch):
    original = tmp_path / "original"
    original.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(original, target_is_directory=True)
    other = tmp_path / "other"
    other_scope = other / "traces" / "pkg-P"
    other_scope.mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("W5_OBSERVER_TRACE_DIR", str(alias / "traces"))
    with publisher._reserve_observer_trace_dir("pkg", "P") as directory:
        alias.unlink()
        alias.symlink_to(other, target_is_directory=True)
        monkeypatch.setenv("W5_OBSERVER_TRACE_DIR", str(other / "traces"))
        publisher._write_observer_trace(directory, "one", {}, edition="invented", package_sha256="pkg")
        scope = original / "traces" / "pkg-P"
        assert (scope / "one.json").is_file()
        scope.rename(scope.with_suffix(".old"))
        scope.symlink_to(other_scope, target_is_directory=True)
        with pytest.raises(ValueError, match="invalid_observer_trace_directory"):
            publisher._write_observer_trace(directory, "two", {}, edition="invented", package_sha256="pkg")
        scope.unlink()
        scope.mkdir(mode=0o700)
        with pytest.raises(ValueError, match="invalid_observer_trace_directory"):
            publisher._write_observer_trace(directory, "two", {}, edition="invented", package_sha256="pkg")
        assert not list(scope.iterdir())
    assert not list(other_scope.iterdir())


def test_replacing_scope_after_validation_still_writes_only_to_reserved_directory(tmp_path, monkeypatch):
    root = tmp_path / "traces"
    monkeypatch.setenv("W5_OBSERVER_TRACE_DIR", str(root))
    scope = root / "pkg-U"
    original = root / "original"
    check_directory = publisher._check_trace_directory

    def replace_after_check(directory):
        check_directory(directory)
        scope.rename(original)
        scope.mkdir(mode=0o700)

    with publisher._reserve_observer_trace_dir("pkg", "U") as directory:
        monkeypatch.setattr(publisher, "_check_trace_directory", replace_after_check)
        publisher._write_observer_trace(directory, "one", {}, edition="invented", package_sha256="pkg")
    assert not list(scope.iterdir())
    assert (original / "one.json").is_file()


def test_alias_in_shared_writable_directory_is_refused(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    target = tmp_path / "target"
    target.mkdir()
    (shared / "alias").symlink_to(target, target_is_directory=True)
    monkeypatch.setenv("W5_OBSERVER_TRACE_DIR", str(shared / "alias" / "traces"))
    with (
        pytest.raises(ValueError, match="invalid_observer_trace_directory"),
        publisher._reserve_observer_trace_dir("pkg", "U"),
    ):
        pytest.fail("alias in shared writable directory was accepted")
    assert not list(target.iterdir())

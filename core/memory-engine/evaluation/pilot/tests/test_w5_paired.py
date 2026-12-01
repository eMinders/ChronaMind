"""Exercise the paired entry point inside a disposable Git repository with invented records."""

import json
import multiprocessing
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from evaluation.harness.config import HarnessConfig, canonical_json
from evaluation.harness.tests.test_config_contract import config_data
from evaluation.pilot.w5_paired import (
    Decision,
    Edition,
    Opportunity,
    Suite,
    digest,
    route_digest,
    run_paired,
    schedule,
    score,
)

EDITION = "invented-01"


def prepare(root: Path, suite: Suite, fault: str = "") -> HarnessConfig:
    base = root / "w5-prospective" / suite / EDITION
    base.mkdir(parents=True)
    config = HarnessConfig.model_validate_json(
        canonical_json({**config_data(), "adapter_configuration_sha256": route_digest(root, suite, EDITION)})
    )
    spec = Edition(
        suite=suite, edition=EDITION, clusters=("alpha", "beta"), public_sha256="0" * 64, sealed_sha256="0" * 64
    )
    public, labels = [], []
    for cluster, noise, step, task in schedule(spec):
        key = dict(cluster=cluster, noise=noise, step=step, task=task)
        cue = step % 2
        public.append({**key, "cue": cue})
        labels.append({**key, "target": cue, "stale_action": 1 if noise == "change" and cluster == "alpha" else None})
    public_bytes = canonical_json(public[1:] if fault == "event" else public)
    sealed_bytes = canonical_json(labels[1:] if fault == "label" else labels)
    (base / "public.json").write_bytes(public_bytes)
    (base / "sealed.json").write_bytes(sealed_bytes)
    manifest = canonical_json(
        {**spec.model_dump(), "public_sha256": digest(public_bytes), "sealed_sha256": digest(sealed_bytes)}
    )
    (base / "edition.json").write_bytes(manifest)
    listing = b"INVENTED TEST RECORD ONLY\n"
    (base / "freeze-list.txt").write_bytes(listing)
    (base / "freeze.json").write_bytes(
        canonical_json(
            dict(
                schema_version=1,
                task="RL-100",
                status="frozen",
                git_tag=f"fixture-{suite}",
                config_sha256=config.execution_sha256(),
                dataset_split_sha256={suite: digest(manifest)},
                freeze_list_path=(base / "freeze-list.txt").relative_to(root).as_posix(),
                freeze_list_sha256=digest(listing),
                signatures=[
                    dict(role=role, signer="invented-" + role, signed_at="2020-01-01T00:00:00Z")
                    for role in ("methodology_owner", "project_lead", "supervisor")
                ],
            )
        )
    )
    for args in (
        ("init", "-q"),
        ("add", "w5-prospective"),
        (
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "commit",
            "-qm",
            "fixture",
        ),
        ("-c", "tag.gpgSign=false", "tag", f"fixture-{suite}"),
    ):
        subprocess.run(["git", *args], cwd=root, check=True)
    return config


def begin(cluster: str, noise: str, arm: str):
    budget = int(arm[2:]) if arm.startswith("P-") else 0

    active = 0

    def decide(event: Opportunity) -> Decision:
        nonlocal budget, active
        if event.task in ("flip", "recover"):
            active = 1 - active
            return Decision(action=active)
        if event.task == "refute":
            return Decision(action=active)
        if event.task == "proposal":
            if cluster == "beta":
                return Decision(action=None)
            return Decision(action=event.cue if arm == "P" else 0)
        personalized = event.task == "form" and budget > 0
        budget -= int(personalized)
        action = event.cue if personalized else 0
        if event.task == "reflection":
            action = int(arm == "X-nosticky" and event.step == 84)
        return Decision(
            action=None if event.task == "recommend" and arm == "X-asserted-only" else action,
            personalized=personalized,
        )

    return decide


def invoke(root: Path, suite: Suite, config: HarnessConfig) -> Path:
    return run_paired(root=root, suite=suite, config=config, confirm=True, edition=EDITION, begin=begin)


@pytest.mark.parametrize("suite", ["P", "U"])
def test_complete_committed_pairs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suite: Suite) -> None:
    config = prepare(tmp_path, suite)
    base = tmp_path / "w5-prospective" / suite / EDITION
    dest = tmp_path / "w5-runs" / suite / EDITION
    original = Path.read_bytes
    opened = []

    def audited(path: Path) -> bytes:
        assert path.is_relative_to(tmp_path)
        if path.name in ("edition.json", "public.json", "sealed.json"):
            assert list((tmp_path / "w5-runs" / ".one-shot").glob("*.json"))
            opened.append(path.name)
        if path.name == "sealed.json":
            assert json.loads(original(dest / "commitment.json"))["prediction_sha256"] == digest(
                original(dest / "predictions.json")
            )
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", audited)
    invoke(tmp_path, suite, config)
    assert opened[-2:] == ["public.json", "sealed.json"]
    predictions = json.loads(original(dest / "predictions.json"))
    assert len(predictions) == (36 if suite == "P" else 2 * 3 * 7 * 68)
    counts = {
        (r["cluster"], r["noise"], r["arm"], r["task"]): r
        for r in json.loads(original(dest / "engineering-counts.json"))
    }
    summary = json.loads(original(dest / "paired-summary.json"))
    if suite == "P":
        assert summary["paired_precision"]["defined"] == 1
        assert summary["paired_precision"]["interval"]["low"] == 0.5
        assert counts["beta", "scenario", "P", "proposal"]["abstained"] == 4
        assert all(counts["alpha", "scenario", "P", t]["matched"] == 1 for t in ("flip", "recover"))
    if suite == "U":
        assert summary["form_stale_rate_change"]["interval"]["high"] == 0.5
        for noise in ("consistent", "violation", "change"):
            assert counts["alpha", noise, "P-10", "reflection"]["recurred"] == 0
            assert counts["alpha", noise, "X-nosticky", "reflection"]["recurred"] == 1
            assert counts["alpha", noise, "X-asserted-only", "recommend"]["abstained"] == 20
        for arm, budget in [("P-0", 0), ("P-5", 5), ("P-10", 10)]:
            cell = counts["alpha", "change", arm, "form"]
            assert (cell["personalized"], cell["scheduled"], cell["matched"]) == (budget, 20, 10 + budget // 2)
    spec = Edition.model_validate_json(original(base / "edition.json"))
    with pytest.raises(ValueError, match="incomplete_or_duplicate_predictions"):
        score(canonical_json(predictions[:-1]), original(base / "sealed.json"), spec)
    opened.clear()
    with pytest.raises(ValueError, match="already_claimed"):
        invoke(tmp_path, suite, config)
    assert not opened


@pytest.mark.parametrize("fault,reason", [("event", "schedule"), ("label", "labels"), ("tamper", "digest_mismatch")])
def test_incomplete_consumes_claim(tmp_path: Path, fault: str, reason: str) -> None:
    config = prepare(tmp_path, "U", fault)
    if fault == "tamper":
        (tmp_path / "w5-prospective/U" / EDITION / "sealed.json").write_bytes(b"[]")
    with pytest.raises(ValueError, match=reason):
        invoke(tmp_path, "U", config)
    dest = tmp_path / "w5-runs/U" / EDITION
    assert (dest / "failure.json").is_file() and not (dest / "engineering-counts.json").exists()
    assert (dest / "commitment.json").exists() == (fault != "event")
    with pytest.raises(ValueError, match="already_claimed"):
        invoke(tmp_path, "U", config)


@pytest.mark.parametrize("fault", ["fallback", "budget"])
def test_invalid_decision_keeps_partial_trace_without_gold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    config = prepare(tmp_path, "U")
    original = Path.read_bytes

    def checked(path: Path) -> bytes:
        assert path.name != "sealed.json"
        return original(path)

    def broken(cluster: str, noise: str, arm: str):
        decide = begin(cluster, noise, arm)

        def act(event: Opportunity) -> Decision:
            if event.step == 23 and arm == "P-0":
                return Decision(action=None if fault == "fallback" else 0, personalized=True)
            return decide(event)

        return act

    monkeypatch.setattr(Path, "read_bytes", checked)
    with pytest.raises(ValueError, match="missing_fallback_action|exposure_budget_exceeded"):
        run_paired(root=tmp_path, suite="U", edition=EDITION, config=config, confirm=True, begin=broken)
    dest = tmp_path / "w5-runs/U" / EDITION
    assert (dest / "predictions.json").stat().st_size > 1
    assert not (dest / "commitment.json").exists()
    with pytest.raises(ValueError, match="already_claimed"):
        invoke(tmp_path, "U", config)


def test_failure_record_reports_stage_without_adapter_content(tmp_path: Path) -> None:
    config = prepare(tmp_path, "P")

    def broken(cluster: str, noise: str, arm: str):
        raise ValueError("invented_private_identifier")

    with pytest.raises(ValueError, match="invented_private_identifier"):
        run_paired(root=tmp_path, suite="P", edition=EDITION, config=config, confirm=True, begin=broken)
    dest = tmp_path / "w5-runs/P" / EDITION
    assert json.loads((dest / "failure.json").read_bytes()) == {"stage": "prediction", "reason": "execution_failed"}
    assert not (dest / "complete.json").exists()


def test_alias_refused_before_guard_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = prepare(tmp_path, "P")
    source = tmp_path / "simulated-excluded-input"
    source.write_bytes(b"never open")
    manifest = tmp_path / "w5-prospective/P" / EDITION / "edition.json"
    manifest.unlink()
    manifest.hardlink_to(source)

    def forbidden(path: Path) -> bytes:
        pytest.fail("alias attempt read bytes")

    monkeypatch.setattr(Path, "read_bytes", forbidden)
    with pytest.raises(ValueError, match="unaliased"):
        invoke(tmp_path, "P", config)


def test_two_suites_share_root_but_never_open_other_edition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p_config = prepare(tmp_path, "P")
    u_config = prepare(tmp_path, "U")
    expected_suite = "P"
    original = Path.read_bytes

    def scoped(path: Path) -> bytes:
        parts = path.relative_to(tmp_path).parts
        if parts[0] == "w5-prospective":
            assert parts[1] == expected_suite
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", scoped)
    invoke(tmp_path, "P", p_config)
    expected_suite = "U"
    invoke(tmp_path, "U", u_config)
    assert len(list((tmp_path / "w5-runs/.one-shot").glob("*.json"))) == 4


def test_concurrent_claim(tmp_path: Path) -> None:
    config = prepare(tmp_path, "P")

    def attempt(_: int) -> str:
        try:
            invoke(tmp_path, "P", config)
            return "completed"
        except ValueError as exc:
            return str(exc)

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(attempt, range(2))) == ["completed", "one_shot_test_run_already_claimed"]


def crash(root: Path, config: HarnessConfig) -> None:
    def interrupt(*args):
        os._exit(41)

    run_paired(root=root, suite="P", config=config, confirm=True, edition=EDITION, begin=interrupt)


def test_process_death_and_route_binding(tmp_path: Path) -> None:
    config = prepare(tmp_path, "P")
    for root, edition in [(tmp_path / "other", EDITION), (tmp_path, "other")]:
        with pytest.raises(ValueError, match="unbound_prospective_route"):
            run_paired(root=root, suite="P", edition=edition, confirm=True, config=config, begin=begin)
    with pytest.raises(ValueError, match="requires_confirmation"):
        run_paired(root=tmp_path, suite="P", edition=EDITION, confirm=False, config=config, begin=begin)
    child = multiprocessing.get_context("spawn").Process(target=crash, args=(tmp_path, config))
    child.start()
    child.join(15)
    assert child.exitcode == 41
    with pytest.raises(ValueError, match="already_claimed"):
        invoke(tmp_path, "P", config)

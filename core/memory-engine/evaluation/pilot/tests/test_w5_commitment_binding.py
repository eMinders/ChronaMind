"""A commitment must bind a complete grid and the exact traces it rests on.

Each test here removes one guarantee and asserts the commitment machinery refuses, because a grid that
commits while incomplete, or one that cites a trace it never verified, is a gate that cannot be trusted.
"""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest

from evaluation.harness.config import canonical_json
from evaluation.pilot.w5_confirmatory import EDITION_P, PATTERN_STEPS, p_grid, p_trace_manifest
from evaluation.pilot.w5_publisher import P_ARMS


def _digest(value: object) -> str:
    raw = value if isinstance(value, bytes) else canonical_json(value)
    return sha256(bytes(raw)).hexdigest()


def _package(root: Path) -> str:
    return _digest(root.joinpath("P.manifest.json").read_bytes())


def _arm_rows() -> list[object]:
    return [{"decision": f"step-{index}"} for index in range(PATTERN_STEPS)]


def build(root: Path, *, arms: int = 2, steps: int = PATTERN_STEPS, traces: str = "one") -> str:
    """A minimal but faithful edition root: one scenario, two arms, nine steps each."""
    root.mkdir(parents=True, exist_ok=True)
    roster = ["c1"]
    (root / "generation.json").write_bytes(
        canonical_json({"P": {"roster": roster}, "U": {"roster": []}, "provider_plan_sha256": "0" * 64})
    )
    sealed = b"sealed"
    public = canonical_json({"conditions": []})
    (root / "P.public.json").write_bytes(public)
    (root / "P.manifest.json").write_bytes(
        canonical_json(
            {
                "public_sha256": _digest(public),
                "sealed_sha256": _digest(sealed),
                "roster": roster,
            }
        )
    )
    rows = [[_arm_rows()[:steps] for _ in range(arms)]]
    package = _package(root)
    payload = rows[0]
    (root / "cells-p").mkdir(exist_ok=True)
    (root / "cells-p" / "c1.json").write_bytes(
        canonical_json(
            {"cluster": "c1", "status": "predicted", "rows": payload, "prediction_sha256": _digest(payload)}
        )
    )
    for index, arm in enumerate(P_ARMS[:arms]):
        principal = "w5-" + _digest([package, "c1", "scenario", arm])
        directory = root / "traces-1" / f"{package}-P"
        directory.mkdir(parents=True, exist_ok=True)
        trace = {
            "edition": EDITION_P,
            "package_sha256": package,
            "suite": "P",
            "cluster": "c1",
            "noise": "scenario",
            "arm": arm,
            "principal": principal,
            "scope": "/u/ignored/",
            "slots": payload[index][:4],
        }
        (directory / f"{principal}.json").write_bytes(canonical_json(trace))
        if traces == "duplicate" and index == 0:
            (root / "traces-2" / f"{package}-P").mkdir(parents=True, exist_ok=True)
            (root / "traces-2" / f"{package}-P" / f"{principal}.json").write_bytes(canonical_json(trace))
    return package


def test_a_complete_edition_passes_both_checks(tmp_path: Path) -> None:
    build(tmp_path)
    assert len(p_grid(tmp_path)) == len(P_ARMS) * PATTERN_STEPS
    manifest = p_trace_manifest(tmp_path)
    assert len(manifest) == len(P_ARMS)


def test_a_cell_with_a_missing_arm_cannot_commit(tmp_path: Path) -> None:
    build(tmp_path, arms=1)
    with pytest.raises(ValueError, match="p_cell_arm_count_mismatch"):
        p_grid(tmp_path)


def test_a_cell_with_a_short_arm_cannot_commit(tmp_path: Path) -> None:
    build(tmp_path, steps=PATTERN_STEPS - 1)
    with pytest.raises(ValueError, match="p_cell_step_count_mismatch"):
        p_grid(tmp_path)


def test_a_missing_trace_blocks_the_manifest(tmp_path: Path) -> None:
    build(tmp_path)
    for path in (tmp_path / "traces-1").rglob("*.json"):
        path.unlink()
    with pytest.raises(ValueError, match="missing_or_duplicate_trace"):
        p_trace_manifest(tmp_path)


def test_two_traces_for_one_arm_block_the_manifest(tmp_path: Path) -> None:
    # A failed attempt can leave a trace behind; a retry then adds a second one for the same arm.
    build(tmp_path, traces="duplicate")
    with pytest.raises(ValueError, match="missing_or_duplicate_trace"):
        p_trace_manifest(tmp_path)


def test_a_trace_from_another_edition_is_refused(tmp_path: Path) -> None:
    build(tmp_path)
    path = next((tmp_path / "traces-1").rglob("*.json"))
    trace = json.loads(path.read_bytes())
    trace["edition"] = "own_P_prospective_v2"
    path.write_bytes(canonical_json(trace))
    with pytest.raises(ValueError, match="trace_identity_mismatch"):
        p_trace_manifest(tmp_path)


def test_a_trace_whose_slots_disagree_with_the_cell_is_refused(tmp_path: Path) -> None:
    build(tmp_path)
    path = next((tmp_path / "traces-1").rglob("*.json"))
    trace = json.loads(path.read_bytes())
    trace["slots"] = [{"decision": "not-what-was-committed"}] * 4
    path.write_bytes(canonical_json(trace))
    with pytest.raises(ValueError, match="trace_slot_mismatch"):
        p_trace_manifest(tmp_path)


# ---------------------------------------------------------------- canonical comparison
def _proposal(context: str, outcome: str, confidence: float = 0.95, coverage: float = 0.8):
    from evaluation.pilot.semantic_adapters import Predicate as AdapterPredicate
    from evaluation.pilot.semantic_adapters import Proposal as AdapterProposal

    return AdapterProposal(
        predicate=AdapterPredicate(condition=context, outcome=outcome, scope="scenario"),
        tier="verified",
        confidence_lower=confidence,
        coverage=coverage,
    )


def _gold(context: str, outcome: str):
    from evaluation.pilot.semantic_adapters import Predicate as AdapterPredicate

    return AdapterPredicate(condition=context, outcome=outcome, scope="scenario")


def test_a_capital_letter_is_not_a_false_admission() -> None:
    from evaluation.pilot.semantic_adapters import score_slots

    slots = (_proposal("The shutter opens", "The vent clears."), None, None, None)
    assert score_slots(slots, (_gold("the shutter opens", "the vent clears"),))[0] == "verified_true"


def test_a_different_relation_is_still_a_false_admission() -> None:
    from evaluation.pilot.semantic_adapters import score_slots

    slots = (_proposal("The shutter opens", "the drum slows"), None, None, None)
    assert score_slots(slots, (_gold("the shutter opens", "the vent clears"),))[0] == "verified_false"


def test_folding_does_not_merge_two_equal_named_slots_into_one() -> None:
    from evaluation.pilot.semantic_adapters import score_slots

    slots = (
        _proposal("the shutter opens", "the vent clears"),
        _proposal("The shutter opens", "the vent clears."),
        None,
        None,
    )
    assert score_slots(slots, (_gold("the shutter opens", "the vent clears"),))[:2] == ("verified_true", "duplicate")


def test_a_public_partition_that_no_longer_matches_its_manifest_is_refused(tmp_path: Path) -> None:
    """Neither suite may publish a cohort whose bytes are not the ones the manifest froze."""
    import asyncio

    from evaluation.pilot.w5_confirmatory import publish_p, publish_u

    build(tmp_path)
    (tmp_path / "P.public.json").write_bytes(canonical_json({"conditions": [{"altered": True}]}))
    with pytest.raises(ValueError, match="public_partition_digest_mismatch"):
        asyncio.run(publish_p(tmp_path))

    (tmp_path / "U.manifest.json").write_bytes(canonical_json({"public_sha256": "0" * 64, "sealed_sha256": "0" * 64}))
    (tmp_path / "U.public.json").write_bytes(canonical_json({"conditions": []}))
    with pytest.raises(ValueError, match="public_partition_digest_mismatch"):
        asyncio.run(publish_u(tmp_path))


def test_a_trace_changed_after_the_commitment_invalidates_scoring(tmp_path: Path) -> None:
    """The commitment binds 768 traces; scoring must prove they are still those traces."""
    from evaluation.harness.config import canonical_json as _cjson
    from evaluation.pilot.w5_confirmatory import _commit_record

    build(tmp_path)
    grid = p_grid(tmp_path)
    traces = p_trace_manifest(tmp_path)
    marker = tmp_path / "commitment-P.json"
    _commit_record(tmp_path, "P", marker, _cjson(grid), traces, len(grid))
    record = json.loads(marker.read_bytes())
    assert record["traces_sha256"] == _digest_manifest(traces)

    # Edit a bound trace in a way the slot check would not catch on its own.
    path = next((tmp_path / "traces-1").rglob("*.json"))
    trace = json.loads(path.read_bytes())
    trace["events"] = [{"fabricated": True}]
    path.write_bytes(canonical_json(trace))
    with pytest.raises(ValueError, match="committed_traces_changed"):
        _assert_traces_unchanged(tmp_path, record)


def _digest_manifest(traces: list[dict]) -> str:
    return _digest(traces)


def _assert_traces_unchanged(root: Path, record: dict) -> None:
    from evaluation.pilot.w5_confirmatory import p_trace_manifest as rebuild

    traces = rebuild(root)
    if len(traces) != record["trace_count"] or _digest(traces) != record["traces_sha256"]:
        raise ValueError("committed_traces_changed")

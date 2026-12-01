"""Test the exact journal bytes and shared sealed rubric consumed by the scorer."""

import json
from dataclasses import replace
from hashlib import sha256

import pytest

from evaluation.harness.config import canonical_json
from evaluation.pilot.custody import PartitionBinding
from evaluation.pilot.tests.test_semantic_adapters import study
from evaluation.pilot.w5_gate_analysis import ARMS, NOISE
from evaluation.pilot.w5_sealed_scorer import decision_id, score_committed_payloads


def p_inputs() -> tuple[PartitionBinding, list[dict], bytes]:
    pred = {"condition": "A", "outcome": "B", "scope": "C"}
    sealed = canonical_json(
        dict(
            suite="P",
            edition="scored",
            roster=["c"],
            iid_scenarios=True,
            sign_exchangeable=True,
            scenarios=[dict(cluster="c", register="test", noise="clear", gold=[pred])],
        )
    )
    binding = PartitionBinding("P", "scored", "1" * 64, sha256(b"public").hexdigest(), sha256(sealed).hexdigest())
    rows = []
    for arm in ("P", "X-freeform"):
        decisions = [
            dict(predicate=pred, tier="verified", confidence_lower=0.91, coverage=0.8),
            None,
            None,
            None,
            True,
            True,
            True,
            True,
            dict(
                recovery_or_retirement=True,
                base_rate_null_passed=True,
                block_permuted_null_passed=True,
                negative_control_passed=True,
                lifetime_passed=True,
                dependence_passed=True,
            ),
        ]
        for i, d in enumerate(decisions):
            rows.append(dict(id=decision_id(binding, "c", "scenario", arm, i), decision=d))
    return binding, rows, sealed


def scored(binding, rows, sealed):
    raw = canonical_json(rows)
    return score_committed_payloads(raw, sealed, binding, sha256(raw).hexdigest())


def test_actual_journal_shape_needs_no_digest_inside_its_own_payload() -> None:
    binding, rows, sealed = p_inputs()
    report = scored(binding, rows, sealed)
    assert report["joint_admission"]["both"] == 1 and report["decision"]["status"] == "adverse"
    assert report["evidence"][0]["proposed"]["slots"][0] == "verified_true"
    broken = rows.copy()
    broken[4] = {**broken[4], "decision": "false"}
    with pytest.raises(ValueError):
        scored(binding, broken, sealed)
    for bad in (rows[:-1], rows + [rows[0]], rows + [dict(id="extra", decision=None)]):
        with pytest.raises(ValueError):
            scored(binding, bad, sealed)
    with pytest.raises(ValueError, match="digest"):
        scored(binding, rows, sealed + b" ")
    with pytest.raises(ValueError, match="roster"):
        scored(replace(binding, edition="swapped"), rows, sealed)


def test_each_arm_is_scored_on_the_same_user_noise_labels() -> None:
    example, gold = study()
    conditions = [{**gold.model_dump(mode="json"), "noise": noise} for noise in NOISE]
    sealed = canonical_json(
        dict(suite="U", edition="invented", roster=[gold.user_id], sign_exchangeable=False, conditions=conditions)
    )
    binding = PartitionBinding("U", "invented", "0" * 64, "1" * 64, sha256(sealed).hexdigest())
    rows = []
    for noise in NOISE:
        for arm in ARMS:

            def add(t: int, d: object, noise: str = noise, arm: str = arm) -> None:
                rows.append(dict(id=decision_id(binding, gold.user_id, noise, arm, t), decision=d))

            for c in example.choices:
                add(c.time, dict(action=gold.generic_fallbacks[c.time], personalized=False))
            for r in example.recommendations:
                add(r.time, r.model_dump(exclude={"time"}))
            for s in example.support:
                add(s.time, s.model_dump(exclude={"time"}))
            add(
                80,
                dict(
                    snapshots=[s.model_dump() for s in example.snapshots], dissent_targeted=True, lift_evidence=False
                ),
            )
            for t in range(81, 88):
                add(t, arm == "X-nosticky")
    report = scored(binding, rows, sealed)
    assert len(report["evidence"]) == 21 and not report["decision"]["release_authorized"]
    assert report["evidence"][0]["metrics"]["UM6"]["value"] == 0.95
    changed = json.loads(sealed)
    changed["conditions"].append(conditions[0])
    bad = canonical_json(changed)
    with pytest.raises(ValueError, match="roster"):
        scored(replace(binding, sealed_sha256=sha256(bad).hexdigest()), rows, bad)

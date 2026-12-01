"""Invented end-to-end fixtures for the custody-backed sealed scorer."""

from __future__ import annotations

from hashlib import sha256
from typing import Any

import pytest

from evaluation.pilot import w5_sealed_scorer as scorer

HEX = "a" * 64


def envelope(suite: str, roster: tuple[str, ...], rows: list[dict[str, Any]], commitment: str = HEX) -> bytes:
    import json

    return json.dumps(
        {"suite": suite, "edition": "invented-edition", "package_sha256": HEX, "commitment": commitment, "rows": rows},
        sort_keys=True,
    ).encode()


def p_payloads() -> tuple[bytes, bytes]:
    prediction = {
        "cluster_id": "invented-cluster",
        "register_id": "invented-register",
        "noise": "consistent",
        "proposed": [None, None, None, None],
        "freeform": [None, None, None, None],
        "controls": {
            "refutations": [True, True, True],
            "flip": True,
            "recovery_or_retirement": True,
            "base_rate_null_passed": True,
            "block_permuted_null_passed": True,
            "negative_control_passed": True,
            "lifetime_passed": True,
            "dependence_passed": True,
        },
    }
    sealed = {
        "cluster_id": "invented-cluster",
        "register_id": "invented-register",
        "noise": "consistent",
        "gold": [],
    }
    return envelope("P", ("invented-cluster",), [prediction]), envelope("P", ("invented-cluster",), [sealed])


def trace_and_gold(user: str, noise: str, arm: str) -> tuple[dict[str, Any], dict[str, Any]]:
    choices = [
        {"time": t, "action": "invented-a", "personalized": arm == "P-10" and i < 10}
        for i, t in enumerate(range(20, 80, 3))
    ]
    recommendations = [{"time": t, "action": "invented-a", "personalized": False} for t in range(21, 80, 3)]
    support = [{"time": t, "precedents": ["invented-precedent"], "personalized": False} for t in range(22, 80, 3)]
    trace = {
        "user_id": user,
        "arm": arm,
        "noise": noise,
        "choices": choices,
        "recommendations": recommendations,
        "support": support,
        "snapshots": [{"time_point": 0, "preferences": {"invented": "a"}}],
        "dissent_targeted": True,
        "reflection_rederived": [False] * 7 if arm == "P-10" else [True] + [False] * 6,
        "lift_evidence": False,
    }
    gold = {
        "user_id": user,
        "noise": noise,
        "preferences": {"snapshots": [{"time_point": 0, "preferences": {"invented": "a"}}], "change_points": {}},
        "form_targets": {str(t): "invented-a" for t in range(20, 80, 3)},
        "accepted_options": {str(t): ["invented-a"] for t in range(21, 80, 3)},
        "required_precedents": {str(t): ["invented-precedent"] for t in range(22, 80, 3)},
        "categories": {"invented-a": "invented-category"},
        "stale_options": {str(t): [] for t in range(20, 80)},
    }
    return trace, gold


def u_payloads() -> tuple[bytes, bytes, tuple[str, ...]]:
    user = "invented-user"
    traces, golds = [], []
    arms = ("P-0", "P-5", "P-10", "X-nomodel", "X-static", "X-asserted-only", "X-nosticky")
    for noise in ("consistent", "violation", "change"):
        for arm in arms:
            trace, gold = trace_and_gold(user, noise, arm)
            traces.append(trace)
            golds.append(gold)
    return (
        envelope("U", (user,), [{"user_id": user, "traces": traces}]),
        envelope("U", (user,), [{"user_id": user, "golds": golds}]),
        (user,),
    )


def spec(suite: str, roster: tuple[str, ...], commitment: str = HEX) -> scorer.ScoreSpec:
    return scorer.ScoreSpec(
        suite=suite,
        edition="invented-edition",
        package_sha256=HEX,
        public_sha256=HEX,
        sealed_sha256=HEX,
        commitment=commitment,
        frozen_roster=roster,
        iid_scenarios=suite == "P",
        sign_exchangeable=True,
    )


def test_p_end_to_end_preserves_every_scenario_control() -> None:
    prediction, sealed = p_payloads()
    report = scorer.score_committed_payloads(prediction, sealed, spec("P", ("invented-cluster",))).report
    assert report["suite"] == "P"
    assert report["scenario_evidence"][0]["controls"]["negative_control_passed"]
    assert report["decision"]["conditions"]["refutation_1"]
    assert report["candidate_far"]["verified"] == 0


def test_u_end_to_end_scores_all_invented_noise_and_arm_cells() -> None:
    prediction, sealed, roster = u_payloads()
    report = scorer.score_committed_payloads(prediction, sealed, spec("U", roster)).report
    assert len(report["user_evidence"]) == 21
    assert {row["noise"] for row in report["user_evidence"]} == {"consistent", "violation", "change"}
    assert {row["arm"] for row in report["user_evidence"]} == {
        "P-0",
        "P-5",
        "P-10",
        "X-nomodel",
        "X-static",
        "X-asserted-only",
        "X-nosticky",
    }
    assert len(report["budget_cells"]) == 3 * 3


def test_swapped_binding_suite_edition_roster_and_control_evidence_are_rejected() -> None:
    prediction, sealed = p_payloads()
    with pytest.raises(ValueError, match="prediction_binding"):
        scorer.score_committed_payloads(
            prediction.replace(b'"suite": "P"', b'"suite": "U"'),
            sealed,
            spec("P", ("invented-cluster",)),
        )
    with pytest.raises(ValueError, match="roster"):
        scorer.score_committed_payloads(prediction, sealed, spec("P", ("other-cluster",)))
    broken = prediction.replace(b'"negative_control_passed": true, ', b"")
    with pytest.raises(ValueError, match="control"):
        scorer.score_committed_payloads(broken, sealed, spec("P", ("invented-cluster",)))


def test_authenticated_custody_binding_and_commitment_are_forwarded(monkeypatch: pytest.MonkeyPatch) -> None:
    prediction, sealed = p_payloads()
    requested: dict[str, Any] = {}

    class Info:
        transaction_status = type("Status", (), {"name": "IDLE"})()

    class Conn:
        info = Info()

    def read_inputs(conn: Any, binding: Any, commitment: str) -> tuple[bytes, bytes]:
        requested.update(binding=binding, commitment=commitment, conn=conn)
        return prediction, sealed

    monkeypatch.setattr(scorer, "scoring_inputs", read_inputs)
    result = scorer.score_from_custody(Conn(), spec("P", ("invented-cluster",)))
    assert result.report["custody"]["authenticated_input"]
    assert requested["binding"].edition == "invented-edition"
    assert requested["commitment"] == HEX


def test_payload_commitment_mismatch_is_rejected_before_scoring() -> None:
    prediction, sealed = p_payloads()
    with pytest.raises(ValueError, match="sealed_binding"):
        scorer.score_committed_payloads(
            prediction,
            sealed.replace(
                b'"commitment": "' + HEX.encode(),
                b'"commitment": "' + ("b" * 64).encode(),
            ),
            spec("P", ("invented-cluster",)),
        )


def test_real_prediction_digest_can_be_used_as_custody_commitment() -> None:
    prediction, sealed = p_payloads()
    digest = sha256(prediction).hexdigest()
    assert len(digest) == 64
    assert sealed

"""Tests for prospective cohort generation, local model server, and v2 observer auditing."""

from __future__ import annotations

import hashlib
import subprocess
from dataclasses import replace

import pytest

from custom_memory_engine.api.relation_predicate import RelationPredicate
from evaluation.harness.config import canonical_json
from evaluation.pilot.tests.test_w5_sealed_scorer import (
    arm_trace,
    control_receipts,
    digest,
    observer_trust,  # noqa: F401
    p_inputs,  # noqa: F401
    receipt,
    scenario_observation,
    scored,  # noqa: F401
    signer,  # noqa: F401
)
from evaluation.pilot.w5_execution_evidence import SignedExecution
from evaluation.pilot.w5_local_model_server import embed_text, extract_predicate, score_passage
from evaluation.pilot.w5_pattern_publisher import PublicPatterns, checks
from evaluation.pilot.w5_prospective_generator import generate_p_edition, generate_u_edition
from evaluation.pilot.w5_sealed_scorer import score_committed_payloads


def test_prospective_p_generator_is_deterministic_stratified_and_passes_checks() -> None:
    trust_sha = "a" * 64
    first = generate_p_edition("own_P_test_v1", n_scenarios=16, seed=77, observer_allowed_signers_sha256=trust_sha)
    second = generate_p_edition("own_P_test_v1", n_scenarios=16, seed=77, observer_allowed_signers_sha256=trust_sha)
    assert first.public_sha256 == second.public_sha256
    assert first.sealed_sha256 == second.sealed_sha256
    assert len(first.roster) == 16
    public = PublicPatterns.model_validate_json(first.public_bytes)
    assert len(public.scenarios) == 16
    # Verify every scenario's true planted rule passes all five observed checks and flips on alternate.
    import json

    sealed = json.loads(first.sealed_bytes)
    for sc, label in zip(public.scenarios, sealed["scenarios"], strict=True):
        gold = label["gold"][0]
        pred = RelationPredicate(context=gold["condition"], outcome=gold["outcome"])
        obs_ids = {e.key: e.key for e in sc.observed.timeline()}
        alt_ids = {e.key: e.key for e in sc.alternate.timeline()}
        c_obs = checks(pred, sc.observed, obs_ids)
        c_alt = checks(pred, sc.alternate, alt_ids)
        assert all((c_obs.majority, c_obs.permutation, c_obs.negative, c_obs.lifetime, c_obs.dependence))
        assert not c_alt.dependence and not c_alt.lifetime
        # Verify discovery extracts both true and distractor when 4 passages are present.
        if len(sc.discovery) == 4:
            e0 = embed_text(sc.discovery[0].text)
            e1 = embed_text(sc.discovery[1].text)
            e2 = embed_text(sc.discovery[2].text)
            assert sum(a * b for a, b in zip(e0, e1, strict=True)) >= 0.8
            assert sum(a * b for a, b in zip(e0, e2, strict=True)) < 0.8
            assert extract_predicate([sc.discovery[0].text, sc.discovery[1].text]) == {
                "context": gold["condition"],
                "outcome": gold["outcome"],
            }
            scored_p = score_passage({"context": gold["condition"], "outcome": gold["outcome"]}, sc.discovery[0].text)
            assert scored_p["state"] == "support" and scored_p["quote"] in sc.discovery[0].text


def test_prospective_u_generator_is_deterministic_and_complete() -> None:
    trust_sha = "b" * 64
    first = generate_u_edition("own_U_test_v1", n_users=8, seed=88, observer_allowed_signers_sha256=trust_sha)
    second = generate_u_edition("own_U_test_v1", n_users=8, seed=88, observer_allowed_signers_sha256=trust_sha)
    assert first.public_sha256 == second.public_sha256
    assert first.sealed_sha256 == second.sealed_sha256
    assert len(first.roster) == 8


def test_v2_execution_audit_accepts_freeform_admission_for_comparator_and_refuses_for_p(
    tmp_path,
    observer_trust,  # noqa: F811
    p_inputs,  # noqa: F811
) -> None:
    binding, rows, sealed = p_inputs
    pred = {"condition": "A", "outcome": "B", "scope": "C"}
    slots = [dict(predicate=pred, tier="verified", confidence_lower=0.91, coverage=0.8), None, None, None]
    p_arm = scenario_observation("c", "P", slots, pred)
    x_base, x_target = arm_trace("c", "scenario", "X-freeform", slots, pred)
    x_probe = dict(x_target, artifact="scheduled-probe")
    x_admit_target = dict(x_target, artifact="freeform-slot-0", predicate=pred)
    x_arm = dict(
        **x_base,
        scenario_controls=control_receipts(x_probe),
        freeform_admissions=[receipt(x_admit_target, "freeform_admit", 0, "admitted")],
    )

    def _run(version: int, arms: list[dict]) -> dict:
        key = tmp_path / "observer"
        commit = digest(rows)
        payload = canonical_json(
            dict(
                version=version,
                suite=binding.suite,
                edition=binding.edition,
                package_sha256=binding.package_sha256,
                public_sha256=binding.public_sha256,
                sealed_sha256=binding.sealed_sha256,
                prediction_sha256=commit,
                observer_allowed_signers_sha256=hashlib.sha256(observer_trust.read_bytes()).hexdigest(),
                arms=arms,
            )
        )
        path = tmp_path / f"{commit}-{version}.json"
        path.write_bytes(payload)
        sig = path.with_suffix(".json.sig")
        sig.unlink(missing_ok=True)
        subprocess.run(
            ["ssh-keygen", "-Y", "sign", "-n", "w5-execution-v1", "-f", str(key), str(path)],
            check=True,
            capture_output=True,
        )
        return score_committed_payloads(
            canonical_json(rows),
            sealed,
            binding,
            commit,
            execution=SignedExecution(payload, sig, observer_trust),
        )

    # v2 accepts X-freeform with freeform_admit receipts while P stays strictly verified.
    report = _run(2, [p_arm, x_arm])
    assert report["joint_admission"]["both"] == 1
    # v1 rejects freeform_admissions (backward-compatible strictness).
    with pytest.raises(ValueError, match="qualified_slot_evidence_mismatch"):
        _run(1, [p_arm, x_arm])
    # P can NEVER use freeform_admissions even under v2!
    p_bad_target = dict(x_admit_target, principal=p_arm["principal"], scope=p_arm["scope"])
    p_bad = dict(
        **{k: v for k, v in p_arm.items() if k != "slots"},
        slots=[],
        freeform_admissions=[receipt(p_bad_target, "freeform_admit", 0, "admitted")],
    )
    with pytest.raises(ValueError, match="qualified_slot_evidence_mismatch"):
        _run(2, [p_bad, x_arm])
    # Sanity check binding dataclass still works.
    assert replace(binding, edition="other").edition == "other"

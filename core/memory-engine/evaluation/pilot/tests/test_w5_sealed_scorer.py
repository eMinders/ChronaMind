"""Test the exact journal bytes and shared sealed rubric consumed by the scorer."""

import json
import subprocess
from dataclasses import asdict, replace
from hashlib import sha256
from unittest.mock import Mock

import pytest

from evaluation.harness.config import canonical_json
from evaluation.pilot.custody import PartitionBinding
from evaluation.pilot.tests.test_semantic_adapters import study
from evaluation.pilot.w5_execution_evidence import CONTROLS, SignedExecution
from evaluation.pilot.w5_gate_analysis import ARMS, NOISE
from evaluation.pilot.w5_sealed_scorer import decision_id, score_committed_payloads, score_from_custody


@pytest.fixture
def p_inputs(observer_trust) -> tuple[PartitionBinding, list[dict], bytes]:
    pred = {"condition": "A", "outcome": "B", "scope": "C"}
    sealed = canonical_json(
        dict(
            observer_allowed_signers_sha256=sha256(observer_trust.read_bytes()).hexdigest(),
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


def digest(value):
    return sha256(canonical_json(value)).hexdigest()


def receipt(target, operation, cycle, effect, **kwargs):
    return dict(
        target=target,
        operation=operation,
        cycle=cycle,
        effect=effect,
        transcript_sha256=digest([target, operation, cycle, effect]),
        **kwargs,
    )


def arm_trace(cluster, noise, arm, observed, predicate):
    principal = f"{cluster}-{noise}-{arm}"
    scope = f"/u/{principal}/"
    target = dict(principal=principal, scope=scope, artifact="artifact", predicate=predicate)
    return dict(
        cluster=cluster,
        noise=noise,
        arm=arm,
        principal=principal,
        scope=scope,
        observed_outputs_sha256=digest(observed),
    ), target


def control_receipts(target):
    return [
        receipt(
            target,
            op,
            i + 1 if op == "refute" else 0,
            "passed",
            evidence_ids=[f"counter-{i}"] if op == "refute" else [],
        )
        for i, op in enumerate(CONTROLS)
    ]


def scenario_observation(cluster, arm, slots, predicate):
    audit, target = arm_trace(cluster, "scenario", arm, slots, predicate)
    probe = dict(target, artifact="scheduled-probe")
    qualified = []
    for i, proposal in enumerate(slots):
        if proposal is None or proposal["tier"] != "verified":
            continue
        candidate = dict(target, artifact=f"candidate-{i}", predicate=proposal["predicate"])
        verify = dict(
            receipt=receipt(candidate, "verify", i, "verified"),
            per_look_holm=receipt(candidate, "per_look_holm", i, "passed"),
            confidence_lower=proposal["confidence_lower"],
            coverage=proposal["coverage"],
            discovery=["early"],
            held_out=["later"],
            negative_controls=["negative"],
            discovery_end=10,
            held_out_start=11,
        )
        qualified.append(dict(slot=i, target=candidate, verification=verify, controls=control_receipts(candidate)))
    return dict(**audit, scenario_controls=control_receipts(probe), slots=qualified)


def invented_observations(binding):
    predicate = dict(condition="A", outcome="B", scope="C")
    arms = []
    if binding.suite == "P":
        observed = [dict(predicate=predicate, tier="verified", confidence_lower=0.91, coverage=0.8), None, None, None]
        for name in ("P", "X-freeform"):
            arms.append(scenario_observation("c", name, observed, predicate))
    else:
        example, rubric = study()
        observed = dict(
            choices=[
                dict(time=c.time, action=rubric.generic_fallbacks[c.time], personalized=False) for c in example.choices
            ],
            recommendations=[r.model_dump() for r in example.recommendations],
            support=[s.model_dump() for s in example.support],
            snapshots=[s.model_dump() for s in example.snapshots],
        )
        for noise in NOISE:
            for name in ARMS:
                arm, target = arm_trace(example.user_id, noise, name, observed, predicate)
                correction = [receipt(target, "infer", 0, "inferred"), receipt(target, "dissent", 0, "retired")]
                for cycle in range(1, 8):
                    rederived = name == "X-nosticky"
                    result = dict(target, artifact=f"new-{cycle}") if rederived else None
                    correction.append(
                        receipt(
                            target,
                            "reflection",
                            cycle,
                            "rederived" if rederived else "suppressed",
                            result_target=result,
                        )
                    )
                arms.append(dict(**arm, correction=correction))
    return arms


@pytest.fixture
def observer_trust(tmp_path):
    key = tmp_path / "observer"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    trust = tmp_path / "allowed_signers"
    trust.write_text("w5-observer " + key.with_suffix(".pub").read_text())

    return trust


@pytest.fixture
def signer(observer_trust, tmp_path):
    trust = observer_trust
    key = tmp_path / "observer"

    def sign(binding, rows, arms=None, *, commitment=None):
        commit = commitment or digest(rows)
        payload = canonical_json(
            dict(
                version=1,
                **asdict(binding),
                prediction_sha256=commit,
                observer_allowed_signers_sha256=sha256(trust.read_bytes()).hexdigest(),
                arms=invented_observations(binding) if arms is None else arms,
            )
        )
        path = tmp_path / (commit + ".json")
        path.write_bytes(payload)
        sig = path.with_suffix(".json.sig")
        sig.unlink(missing_ok=True)
        subprocess.run(
            ["ssh-keygen", "-Y", "sign", "-n", "w5-execution-v1", "-f", str(key), str(path)],
            check=True,
            capture_output=True,
        )
        return SignedExecution(payload, sig, trust)

    return sign


@pytest.fixture
def scored(signer):
    def score(binding, rows, sealed, arms=None):
        return score_committed_payloads(
            canonical_json(rows), sealed, binding, digest(rows), execution=signer(binding, rows, arms)
        )

    return score


def test_actual_journal_shape_needs_no_digest_inside_its_own_payload(scored, p_inputs) -> None:
    binding, rows, sealed = p_inputs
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


def test_signed_mixed_admission_gate_separates_probe_outcomes_from_slot_applicability(scored, p_inputs):
    binding, template, sealed = p_inputs
    label = json.loads(sealed)
    clusters = [f"invented-{i}" for i in range(384)]
    scenario = label["scenarios"][0]
    sealed = canonical_json(dict(label, roster=clusters, scenarios=[dict(scenario, cluster=c) for c in clusters]))
    binding = replace(binding, sealed_sha256=sha256(sealed).hexdigest())
    good = template[0]["decision"]
    wrong = dict(good, predicate=dict(good["predicate"], outcome="other"))
    rows = []
    arms = []
    for i, cluster in enumerate(clusters):
        for name in ("P", "X-freeform"):
            if name == "P":
                admission = good if i < 382 else None
            else:
                admission = wrong if i < 10 or i == 382 else None
            provisional = dict(good, tier="provisional") if name == "X-freeform" or i == 0 else None
            slots = [admission, dict(good, tier="proposed"), provisional, None]
            arms.append(scenario_observation(cluster, name, slots, good["predicate"]))
            decisions = [*slots, True, True, True, True, dict(template[8]["decision"])]
            for step, decision in enumerate(decisions):
                rows.append(dict(id=decision_id(binding, cluster, "scenario", name, step), decision=decision))

    report = scored(binding, rows, sealed, arms)
    assert report["decision"]["status"] == "success"
    assert report["joint_admission"] == dict(both=10, P_only=372, X_only=1, neither=1)
    for cell in report["slot_counts"]:
        n = report["joint_admission"][cell["status"]]
        assert cell["counts"]["proposed"] == n
        expected_provisional = n if cell["arm"] == "X-freeform" else int(cell["status"] == "both")
        assert cell["counts"]["provisional"] == expected_provisional
    empty = report["evidence"][-1]["control_evidence"]["P"]
    assert empty["slot_controls"] == [None] * 4
    assert all(empty["scenario_probes"])

    comparator_probe = next(c for c in arms[1]["slots"][0]["controls"] if c["operation"] == "lifetime")
    comparator_probe["effect"] = "failed"
    rows[17]["decision"]["lifetime_passed"] = False
    comparator_failure = scored(binding, rows, sealed, arms)["decision"]
    assert comparator_failure["adverse"] == ["lifetime"] and not comparator_failure["statistical_success"]
    comparator_probe["effect"] = "passed"
    rows[17]["decision"]["lifetime_passed"] = True

    # The last scenario has no qualified candidate on either arm. Its scheduled
    # lifetime probe still counts even though all candidate receipts are inapplicable.
    probes = arms[-2]["scenario_controls"]
    probes[8]["effect"] = "failed"
    rows[-10]["decision"]["lifetime_passed"] = False
    decision = scored(binding, rows, sealed, arms)["decision"]
    assert decision["status"] == "adverse" and decision["adverse"] == ["lifetime"]
    probes.pop(8)
    with pytest.raises(ValueError, match="incomplete_control_receipts"):
        scored(binding, rows, sealed, arms)


def test_failed_comparator_control_blocks_g5_success(scored, p_inputs):
    binding, rows, sealed = p_inputs
    arms = invented_observations(binding)
    next(c for c in arms[1]["slots"][0]["controls"] if c["operation"] == "lifetime")["effect"] = "failed"
    rows[17]["decision"]["lifetime_passed"] = False
    report = scored(binding, rows, sealed, arms)
    assert report["decision"]["status"] == "adverse"
    assert "lifetime" in report["decision"]["adverse"]


def test_valid_signature_from_different_enrollment_is_refused(scored, p_inputs):
    binding, rows, sealed = p_inputs
    other_enrollment = canonical_json(dict(json.loads(sealed), observer_allowed_signers_sha256="f" * 64))
    with pytest.raises(ValueError, match="unenrolled_execution_observer"):
        scored(replace(binding, sealed_sha256=sha256(other_enrollment).hexdigest()), rows, other_enrollment)


def test_observed_adverse_control_is_reported(scored, p_inputs):
    binding, rows, sealed = p_inputs
    arms = invented_observations(binding)
    next(c for c in arms[0]["slots"][0]["controls"] if c["operation"] == "lifetime")["effect"] = "failed"
    rows[8]["decision"]["lifetime_passed"] = False
    report = scored(binding, rows, sealed, arms)
    assert report["evidence"][0]["lifetime_passed"] is False
    assert report["decision"]["status"] == "adverse"


@pytest.fixture
def u_inputs(observer_trust):
    example, gold = study()
    conditions = [{**gold.model_dump(mode="json"), "noise": noise} for noise in NOISE]
    sealed = canonical_json(
        dict(
            observer_allowed_signers_sha256=sha256(observer_trust.read_bytes()).hexdigest(),
            suite="U",
            edition="invented",
            roster=[gold.user_id],
            sign_exchangeable=False,
            conditions=conditions,
        )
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
    return binding, rows, sealed


def test_each_arm_is_scored_on_the_same_user_noise_labels(scored, u_inputs) -> None:
    binding, rows, sealed = u_inputs
    report = scored(binding, rows, sealed)
    assert len(report["evidence"]) == 21 and not report["decision"]["release_authorized"]
    assert report["evidence"][0]["metrics"]["UM6"]["value"] == 0.95
    changed = json.loads(sealed)
    changed["conditions"].append(changed["conditions"][0])
    bad = canonical_json(changed)
    with pytest.raises(ValueError, match="roster"):
        scored(replace(binding, sealed_sha256=sha256(bad).hexdigest()), rows, bad)


def test_custody_authenticates_observer_before_sealed_read(signer, monkeypatch, tmp_path, p_inputs):
    binding, rows, sealed = p_inputs
    raw = canonical_json(rows)
    commitment = digest(rows)
    proof = signer(binding, rows)
    monkeypatch.setenv("W5_OBSERVER_ARCHIVE", str(tmp_path))
    monkeypatch.setenv("W5_OBSERVER_ALLOWED_SIGNERS", str(proof.allowed_signers))
    reads = []
    conn = Mock()

    def read(conn, expected, sha):
        reads.append((expected, sha))
        return raw, sealed

    monkeypatch.setattr("evaluation.pilot.w5_sealed_scorer.scoring_inputs", read)
    wrong_trust = tmp_path / "other-signers"
    wrong_trust.write_text("")
    monkeypatch.setenv("W5_OBSERVER_ALLOWED_SIGNERS", str(wrong_trust))
    with pytest.raises(ValueError, match="signature"):
        score_from_custody(conn, binding, commitment)
    monkeypatch.setenv("W5_OBSERVER_ALLOWED_SIGNERS", str(proof.allowed_signers))
    with pytest.raises(ValueError, match="binding"):
        score_from_custody(conn, replace(binding, edition="other"), commitment)
    assert not reads
    assert score_from_custody(conn, binding, commitment)["execution_audit_sha256"] == sha256(proof.payload).hexdigest()
    assert reads == [(binding, commitment)]
    with pytest.raises(ValueError, match="required"):
        score_committed_payloads(raw, sealed, binding, commitment)
    with pytest.raises(ValueError, match="signature"):
        score_committed_payloads(
            raw, sealed, binding, commitment, execution=replace(proof, payload=proof.payload + b" ")
        )
    with pytest.raises(ValueError, match="binding"):
        score_committed_payloads(raw + b" ", sealed, binding, sha256(raw + b" ").hexdigest(), execution=proof)


@pytest.mark.parametrize(
    "defect",
    [
        "missing_slot",
        "missing_slot_control",
        "missing_scenario_probes",
        "wrong_predicate",
        "wrong_scope",
        "wrong_principal",
        "confidence",
        "overlap",
        "holm",
        "refute",
        "lifetime",
        "replay",
        "null",
        "permutation",
        "negative",
        "dependence",
    ],
)
def test_signed_qualification_and_controls_must_match_observed_target(scored, defect, p_inputs):
    binding, rows, sealed = p_inputs
    arms = invented_observations(binding)
    slot = arms[0]["slots"][0]
    verify = slot["verification"]
    controls = slot["controls"]
    if defect == "missing_slot":
        arms[0]["slots"] = []
    elif defect == "missing_slot_control":
        controls.pop()
    elif defect == "missing_scenario_probes":
        del arms[0]["scenario_controls"]
    elif defect == "wrong_predicate":
        slot["target"]["predicate"]["scope"] = "other"
    elif defect in ("wrong_scope", "wrong_principal"):
        controls[1]["target"] = dict(slot["target"], **{defect.removeprefix("wrong_"): "other"})
    elif defect == "confidence":
        verify["confidence_lower"] = 0.89
    elif defect == "overlap":
        verify["held_out"] = verify["discovery"]
    elif defect == "holm":
        verify["per_look_holm"]["effect"] = "failed"
    elif defect == "refute":
        controls[2]["cycle"] = 1
    elif defect == "replay":
        controls[2]["transcript_sha256"] = controls[1]["transcript_sha256"]
    else:
        index = {"lifetime": 8, "null": 5, "permutation": 6, "negative": 7, "dependence": 9}[defect]
        controls[index]["effect"] = "failed"
    with pytest.raises(ValueError):
        scored(binding, rows, sealed, arms)


@pytest.mark.parametrize(
    "defect", ["missing", "cycle", "scope", "target", "lift", "recurrence", "outputs", "paired_probe"]
)
def test_signed_dissent_and_each_scheduler_cycle_must_match(scored, defect, u_inputs):
    binding, rows, sealed = u_inputs
    arms = invented_observations(binding)
    a = next(a for a in arms if a["arm"] == "X-nosticky")
    correction = a["correction"]
    if defect == "missing":
        correction.pop()
    elif defect == "cycle":
        correction[3]["cycle"] = 1
    elif defect == "scope":
        correction[3]["target"] = dict(correction[3]["target"], scope="/other/")
    elif defect == "target":
        correction[4]["result_target"]["artifact"] = correction[0]["target"]["artifact"]
    elif defect == "lift":
        correction[4]["evidence_ids"] = ["new-lift"]
    elif defect == "recurrence":
        correction[5].update(effect="suppressed", result_target=None)
    elif defect == "outputs":
        a["observed_outputs_sha256"] = "2" * 64
    else:
        other = dict(condition="other", outcome="B", scope="C")
        for r in correction:
            r["target"]["predicate"] = other
            if r.get("result_target"):
                r["result_target"]["predicate"] = other
    with pytest.raises(ValueError):
        scored(binding, rows, sealed, arms)

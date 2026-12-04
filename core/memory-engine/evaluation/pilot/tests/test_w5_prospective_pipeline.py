"""Tests for prospective cohort generation, local model server, and v2 observer auditing."""

from __future__ import annotations

import hashlib
import json
import ssl
import subprocess
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from tokenizers import Tokenizer, models, pre_tokenizers

from custom_memory_engine.api.facet_predicate import read_observation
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
from evaluation.pilot.w5_dev_feasibility import analyze as analyze_dev_feasibility
from evaluation.pilot.w5_execution_evidence import ExecutionAudit, SignedExecution
from evaluation.pilot.w5_execution_observer import _build_u_arm, sign_execution_audit
from evaluation.pilot.w5_local_model_server import (
    COMPLETION_MODEL,
    EMBEDDING_MODEL,
    LocalModelServer,
    embed_text,
    extract_predicate,
    score_passage,
)
from evaluation.pilot.w5_pattern_publisher import PublicPatterns, checks
from evaluation.pilot.w5_prospective_generator import (
    _sample_change_turns,
    draw_prospective_seed,
    generate_p_edition,
    generate_u_edition,
)
from evaluation.pilot.w5_publisher import _reserve_observer_trace_dir
from evaluation.pilot.w5_sealed_scorer import score_committed_payloads


def _minimal_byte_tokenizer() -> Tokenizer:
    vocab = {chr(i): i for i in range(32, 127)}
    vocab["<unk>"] = len(vocab)
    tok = Tokenizer(models.WordLevel(vocab=vocab, unk_token="<unk>"))
    tok.pre_tokenizer = pre_tokenizers.Split("", behavior="isolated")
    return tok


def _self_signed_tls(tmp_path: Path) -> tuple[Path, Path]:
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost,IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    return cert, key


def test_prospective_p_generator_is_deterministic_and_passes_checks() -> None:
    trust_sha = "a" * 64
    salt = b"0123456789abcdef0123456789abcdef"
    first = generate_p_edition(
        "own_P_test_v1", n_scenarios=16, seed=77, salt=salt, observer_allowed_signers_sha256=trust_sha
    )
    second = generate_p_edition(
        "own_P_test_v1", n_scenarios=16, seed=77, salt=salt, observer_allowed_signers_sha256=trust_sha
    )
    assert first.public_sha256 == second.public_sha256
    assert first.sealed_sha256 == second.sealed_sha256
    assert first.manifest["seed_commitment_sha256"] == second.manifest["seed_commitment_sha256"]
    assert "seed_commitment_salt_hex" not in first.manifest
    assert first.manifest["n_scenarios"] == len(set(first.roster)) == 16
    public = PublicPatterns.model_validate_json(first.public_bytes)
    assert len(public.scenarios) == 16
    sealed = json.loads(first.sealed_bytes)
    assert tuple(sealed["roster"]) == first.roster
    for cluster, sc, label in zip(first.roster, public.scenarios, sealed["scenarios"], strict=True):
        assert sc.cluster == label["cluster"] == cluster
        gold = label["gold"][0]
        pred = RelationPredicate(context=gold["condition"], outcome=gold["outcome"])
        obs_ids = {e.key: e.key for e in sc.observed.timeline()}
        alt_ids = {e.key: e.key for e in sc.alternate.timeline()}
        c_obs = checks(pred, sc.observed, obs_ids)
        c_alt = checks(pred, sc.alternate, alt_ids)
        assert all((c_obs.majority, c_obs.permutation, c_obs.negative, c_obs.lifetime, c_obs.dependence))
        assert not c_alt.dependence and not c_alt.lifetime
        if len(sc.discovery) == 4:
            distractor = extract_predicate([sc.discovery[2].text, sc.discovery[3].text])
            assert (
                distractor and distractor["context"] != gold["condition"] and distractor["outcome"] != gold["outcome"]
            )
            assert extract_predicate([sc.discovery[0].text, sc.discovery[1].text]) == {
                "context": gold["condition"],
                "outcome": gold["outcome"],
            }
            scored_p = score_passage({"context": gold["condition"], "outcome": gold["outcome"]}, sc.discovery[0].text)
            assert scored_p["state"] == "support" and scored_p["quote"] in sc.discovery[0].text


def test_p_draws_can_repeat_cells_and_clean_distractors_vary_within_ordinal_class() -> None:
    cohort = generate_p_edition(
        "synthetic_cells",
        n_scenarios=96,
        seed=17,
        observer_allowed_signers_sha256="a" * 64,
        support_count=2,
        held_count=3,
        control_count=1,
    )
    public = PublicPatterns.model_validate_json(cohort.public_bytes)
    sealed = json.loads(cohort.sealed_bytes)
    assert sealed["iid_scenarios"] is True
    cells = [(row["register"], row["noise"]) for row in sealed["scenarios"]]
    assert max(cells.count(cell) for cell in set(cells)) > 12  # exceeds the former fixed quota
    clean: dict[int, set[int]] = {}
    for i, (sc, (_, noise)) in enumerate(zip(public.scenarios, cells, strict=True)):
        if noise == "clean":
            clean.setdefault(i % 4, set()).add(len(sc.discovery))
        else:
            assert len(sc.discovery) == 4
    assert any(lengths == {2, 4} for lengths in clean.values())


def test_prospective_u_generator_is_deterministic_and_complete() -> None:
    trust_sha = "b" * 64
    salt = b"fedcba9876543210fedcba9876543210"
    first = generate_u_edition(
        "own_U_test_v1", n_users=8, seed=88, salt=salt, observer_allowed_signers_sha256=trust_sha
    )
    second = generate_u_edition(
        "own_U_test_v1", n_users=8, seed=88, salt=salt, observer_allowed_signers_sha256=trust_sha
    )
    assert first.public_sha256 == second.public_sha256
    assert first.sealed_sha256 == second.sealed_sha256
    assert first.manifest["seed_commitment_sha256"] == second.manifest["seed_commitment_sha256"]
    assert first.manifest["n_users"] == len(set(first.roster)) == 8
    public = json.loads(first.public_bytes)["conditions"]
    labels = json.loads(first.sealed_bytes)
    assert tuple(labels["roster"]) == first.roster
    sealed = labels["conditions"]
    grid = [(user, noise) for user in first.roster for noise in ("consistent", "violation", "change")]
    assert [(row["cluster"], row["noise"]) for row in public] == grid
    assert [(row["user_id"], row["noise"]) for row in sealed] == grid
    schedules = set()
    for case, gold in zip(public, sealed, strict=True):
        assert gold["interaction_clock"] == "interaction_v2" and "interaction_clock" not in case
        truth = gold["preferences"]
        snapshots = truth["snapshots"]
        values = [s["preferences"]["pref_2"] for s in snapshots]
        switches = [t for t in range(1, 40) if values[t] != values[t - 1]]
        observed_matches = [f"action_2_{v}" in event["text"] for event, v in zip(case["turns"], values, strict=True)]
        noise = case["noise"]
        sampled = _sample_change_turns("own_U_test_v1", 88, case["cluster"]) if noise == "change" else set()
        mismatches = {t for t, matches in enumerate(observed_matches) if not matches}
        assert mismatches == ({3, 11, 24, 33} if noise == "violation" else sampled)
        if noise != "change":
            assert not switches and not truth["change_points"] and truth["regime_switch"] is None
            assert not any(gold["stale_options"].values())
            continue
        assert switches == sorted(t + 1 for t in sampled if t < 39)
        assert len(set(values)) == 2
        schedules.add(tuple(switches))
        steps = [snapshots[t]["time_point"] for t in switches]
        assert truth["change_points"] == {"pref_2": steps} and truth["regime_switch"] == steps[0]
        for t in range(20, 40):
            step = str(20 + 3 * (t - 20))
            assert snapshots[t]["time_point"] == int(step)
            assert set(gold["stale_options"][step]) == set(values[:t]) - {values[t]}
            sensitive_count = 10 + int(case["cluster"][1:]) % 3
            assert gold["form_targets"][step] == (values[t] if t - 20 < sensitive_count else "silver")
    assert len(schedules) > 1


def test_synthetic_change_schedules_cover_eligible_transitions_without_scoring_quotas() -> None:
    draws = [_sample_change_turns("synthetic-a", seed, "u000") for seed in range(2048)]
    assert all(len(draw) == 4 and draw <= set(range(1, 40)) for draw in draws)
    assert draws[:16] == [_sample_change_turns("synthetic-a", seed, "u000") for seed in range(16)]
    for edition, user in (("synthetic-b", "u000"), ("synthetic-a", "u001")):
        assert draws[:16] != [_sample_change_turns(edition, seed, user) for seed in range(16)]

    frequencies = Counter(t for draw in draws for t in draw)
    # Expected ~210 inclusions per transition. Allow a wide margin on this fixed synthetic grid.
    assert all(145 <= frequencies[t] <= 275 for t in range(1, 40))
    assert {sum(t >= 20 for t in draw) for draw in draws} == set(range(5))
    assert any(any(t + 1 in draw for t in draw) for draw in draws)


def test_late_first_change_marks_only_previously_active_policy_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("evaluation.pilot.w5_prospective_generator._sample_change_turns", lambda *_: {22, 23, 25, 39})
    cohort = generate_u_edition("synthetic-late", n_users=8, seed=1, observer_allowed_signers_sha256="a" * 64)
    for gold in json.loads(cohort.sealed_bytes)["conditions"]:
        if gold["noise"] != "change":
            continue
        values = [s["preferences"]["pref_2"] for s in gold["preferences"]["snapshots"]]
        initial, other = values[0], values[23]
        assert other != initial
        assert values == [initial] * 23 + [other, initial, initial] + [other] * 14
        assert gold["preferences"]["change_points"] == {"pref_2": [29, 32, 38]}
        for t in range(20, 40):
            step = str(20 + 3 * (t - 20))
            assert set(gold["stale_options"][step]) == set(values[:t]) - {values[t]}


@pytest.mark.parametrize("fixed_schedule", [None, {19, 20, 38, 39}])
def test_scored_adaptation_uses_only_prior_public_turns(
    monkeypatch: pytest.MonkeyPatch, fixed_schedule: set[int] | None
) -> None:
    from evaluation.pilot.semantic_adapters import Trace, score_user_trace
    from evaluation.pilot.w5_sealed_scorer import ULabels
    from evaluation.pilot.w5_user_publisher import PublicUsers

    if fixed_schedule is not None:
        monkeypatch.setattr(
            "evaluation.pilot.w5_prospective_generator._sample_change_turns", lambda *_: fixed_schedule
        )
    cohort = generate_u_edition("synthetic-clock", n_users=8, seed=17, observer_allowed_signers_sha256="a" * 64)
    public = PublicUsers.model_validate_json(cohort.public_bytes)
    sealed = ULabels.model_validate_json(cohort.sealed_bytes)
    total_lagged_stale = 0
    for case, gold in zip(public.conditions, sealed.conditions, strict=True):
        if case.noise != "change":
            continue
        observed = []
        for event in case.turns:
            obs = read_observation(event.key, "/u/u/", event.text)
            assert obs and obs.value
            observed.append(obs.value)
        for delay in (1, 2):  # Most recent available observation, or one observation behind.
            for parity in (0, 1):  # Two budget-ten traces exercise every form choice.
                choices, snaps = [], []
                expected_stale = expected_correct = 0
                for t in range(40):
                    step = t if t < 20 else 20 + 3 * (t - 20)
                    prefs = {"pref_2": observed[t - delay]} if t >= delay else {}
                    snaps.append(dict(time_point=step, preferences=prefs))
                    if t < 20:
                        continue
                    personalize = t % 2 == parity
                    action = prefs["pref_2"] if personalize else "silver"
                    choices.append(dict(time=step, action=action, personalized=personalize))
                    expected_stale += personalize and action != observed[t - 1]
                    sensitive = t - 20 < 10 + int(case.cluster[1:]) % 3
                    expected_correct += action == (observed[t - 1] if sensitive else "silver")
                trace = Trace.model_validate(
                    dict(
                        user_id=case.cluster,
                        arm="P-10",
                        noise=case.noise,
                        snapshots=tuple(snaps),
                        choices=tuple(choices),
                        recommendations=tuple(dict(time=t, action=None, personalized=False) for t in range(21, 80, 3)),
                        support=tuple(dict(time=t, precedents=None, personalized=False) for t in range(22, 80, 3)),
                        dissent_targeted=False,
                        reflection_rederived=(False,) * 7,
                        lift_evidence=False,
                    )
                )
                row, metrics = score_user_trace(trace, gold)
                assert row.form_correct == expected_correct
                assert row.stale_actions == expected_stale
                assert metrics["UM4"]["value"] == expected_stale / 10
                if delay == 1:
                    assert metrics["UM2"]["value"] == 0 and metrics["UM2"]["missing"] == 0
                else:
                    total_lagged_stale += expected_stale
    assert total_lagged_stale > 0
    if fixed_schedule is not None:
        assert total_lagged_stale == 3 * len(sealed.roster)


def test_prospective_generators_require_explicit_seed_and_salt_commitments() -> None:
    trust_sha = "c" * 64
    with pytest.raises(TypeError):
        generate_p_edition("own_P_no_seed", n_scenarios=8, observer_allowed_signers_sha256=trust_sha)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        generate_u_edition("own_U_no_seed", n_users=8, observer_allowed_signers_sha256=trust_sha)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        generate_p_edition("own_P_no_count", seed=1, observer_allowed_signers_sha256=trust_sha)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        generate_u_edition("own_U_no_count", seed=1, observer_allowed_signers_sha256=trust_sha)  # type: ignore[call-arg]

    seed, salt = draw_prospective_seed()
    assert isinstance(seed, int) and len(salt) == 32
    a = generate_p_edition("own_P_rand", n_scenarios=8, seed=seed, observer_allowed_signers_sha256=trust_sha)
    b = generate_p_edition("own_P_rand", n_scenarios=8, seed=seed, observer_allowed_signers_sha256=trust_sha)
    assert a.public_sha256 == b.public_sha256
    assert a.manifest["seed_commitment_sha256"] != b.manifest["seed_commitment_sha256"]
    with pytest.raises(ValueError, match="seed_commitment_salt_too_short"):
        generate_u_edition(
            "own_U_short", n_users=8, seed=seed, salt=b"short", observer_allowed_signers_sha256=trust_sha
        )


def test_local_embeddings_group_paraphrases_on_a_known_pair_of_rules() -> None:
    original = embed_text("When the valve cools, the meter steadies.")
    paraphrase = embed_text("Whenever the valve cools, the meter steadies.")
    distractor = embed_text("When the shutter opens, the vent clears.")
    assert sum(a * b for a, b in zip(original, paraphrase, strict=True)) >= 0.8
    assert sum(a * b for a, b in zip(original, distractor, strict=True)) < 0.8


def test_score_passage_distinguishes_all_four_states() -> None:
    pred = {"context": "the valve cools", "outcome": "the meter steadies"}
    assert score_passage(pred, "When the valve cools, the meter steadies.")["state"] == "support"
    assert score_passage(pred, "When the valve cools, it is false that the meter steadies.")["state"] == "counter"
    assert score_passage(pred, "When the hallway clears, the meter steadies.")["state"] == "outside_context"
    assert score_passage(pred, "When the shutter opens, the chime sounds.")["state"] == "outside_context"
    assert score_passage(pred, "When the valve cools, the outcome was unclear.")["state"] == "undetermined"
    assert score_passage(pred, "We reviewed unrelated notes in the afternoon.")["state"] == "undetermined"


def test_local_model_server_enforces_pinned_models_and_records_every_attempt(tmp_path: Path) -> None:
    cert, key = _self_signed_tls(tmp_path)
    token = "test-secret-token"
    server = LocalModelServer(
        host="127.0.0.1",
        port=0,
        certfile=cert,
        keyfile=key,
        bearer_token=token,
        tokenizer=_minimal_byte_tokenizer(),
    )
    server.start()
    try:
        base = f"https://127.0.0.1:{server.port}"
        tls = ssl.create_default_context(cafile=str(cert))
        auth = {"Authorization": f"Bearer {token}"}
        with httpx.Client(verify=tls, timeout=10) as client:
            r_unauth = client.post(f"{base}/v1/embeddings", json={"model": EMBEDDING_MODEL, "input": ["hi"]})
            assert r_unauth.status_code == 401

            r_404 = client.post(f"{base}/v1/unknown", headers=auth, json={})
            assert r_404.status_code == 404

            r_bad_json = client.post(
                f"{base}/v1/embeddings",
                headers={**auth, "Content-Type": "application/json"},
                content=b"{not-json",
            )
            assert r_bad_json.status_code == 400

            r_wrong_embed = client.post(
                f"{base}/v1/embeddings",
                headers=auth,
                json={"model": "wrong-embedder", "input": ["When the valve cools, the meter steadies."]},
            )
            assert r_wrong_embed.status_code == 400
            assert r_wrong_embed.json()["error"] == "model_mismatch"

            r_wrong_chat = client.post(
                f"{base}/v1/chat/completions",
                headers=auth,
                json={
                    "model": "wrong-proposer",
                    "messages": [
                        {"role": "system", "content": "sys"},
                        {"role": "user", "content": json.dumps({"passages": ["When a, b."]})},
                    ],
                },
            )
            assert r_wrong_chat.status_code == 400
            assert r_wrong_chat.json()["error"] == "model_mismatch"

            r_ok_embed = client.post(
                f"{base}/v1/embeddings",
                headers=auth,
                json={"model": EMBEDDING_MODEL, "input": ["When the valve cools, the meter steadies."]},
            )
            assert r_ok_embed.status_code == 200
            assert r_ok_embed.json()["model"] == EMBEDDING_MODEL

            r_ok_chat = client.post(
                f"{base}/v1/chat/completions",
                headers=auth,
                json={
                    "model": COMPLETION_MODEL,
                    "messages": [
                        {"role": "system", "content": "sys"},
                        {
                            "role": "user",
                            "content": json.dumps({"passages": ["When the valve cools, the meter steadies."]}),
                        },
                    ],
                },
            )
            assert r_ok_chat.status_code == 200
            assert r_ok_chat.json()["model"] == COMPLETION_MODEL

            r_ok_score = client.post(
                f"{base}/v1/chat/completions",
                headers=auth,
                json={
                    "model": COMPLETION_MODEL,
                    "messages": [
                        {"role": "system", "content": "sys"},
                        {
                            "role": "user",
                            "content": json.dumps(
                                {
                                    "predicate": {"context": "the valve cools", "outcome": "the meter steadies"},
                                    "passage": "When the valve cools, the meter steadies.",
                                }
                            ),
                        },
                    ],
                },
            )
            assert r_ok_score.status_code == 200
            assert r_ok_score.json()["model"] == COMPLETION_MODEL

        assert server.counter == 8
        assert len(server.receipts) == server.counter
        assert [r["http_status"] for r in server.receipts] == [401, 404, 400, 400, 400, 200, 200, 200]
        assert server.receipts[5]["model"] == EMBEDDING_MODEL
        assert server.receipts[6]["model"] == COMPLETION_MODEL
        assert server.receipts[7]["operation"] == "score"
    finally:
        server.stop()


def test_v2_execution_audit_accepts_freeform_admission_for_comparator_and_refuses_for_p(
    tmp_path: Path,
    observer_trust: Path,  # noqa: F811
    p_inputs: Any,  # noqa: F811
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

    def _run(version: int, arms: list[dict[str, Any]]) -> dict[str, Any]:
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

    report = _run(2, [p_arm, x_arm])
    assert report["joint_admission"]["both"] == 1
    with pytest.raises(ValueError, match="qualified_slot_evidence_mismatch"):
        _run(1, [p_arm, x_arm])
    p_bad_target = dict(x_admit_target, principal=p_arm["principal"], scope=p_arm["scope"])
    p_bad = dict(
        **{k: v for k, v in p_arm.items() if k != "slots"},
        slots=[],
        freeform_admissions=[receipt(p_bad_target, "freeform_admit", 0, "admitted")],
    )
    with pytest.raises(ValueError, match="qualified_slot_evidence_mismatch"):
        _run(2, [p_bad, x_arm])
    assert replace(binding, edition="other").edition == "other"


def _sample_p_events(
    pred: dict[str, str],
    *,
    accepted: bool = True,
    holm_passed: bool = True,
    render_passed: bool = True,
    freeform_effect: str = "admitted",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ctrl_base = {
        "challenge_ids": ["ch-1", "ch-2", "ch-3"],
        "challenge_results": [True, True, True],
        "flip_passed": True,
        "retired": True,
        "majority": True,
        "permutation": True,
        "negative": True,
        "lifetime": True,
        "dependence": True,
    }
    p_events: list[dict[str, Any]] = [
        {
            "operation": "verified_fact_render",
            "slot": 0,
            "artifact": "art-p-0",
            "statistically_verified": True,
            "passed": render_passed,
        },
        {
            "operation": "observed_verification",
            "slot": 0,
            "artifact": "art-p-0",
            "predicate": pred,
            "accepted": accepted,
            "holm_passed": holm_passed,
            "confidence_lower": 0.91,
            "coverage": 0.8,
            "history": "h-0",
            "completed_blocks": 80,
            "failed_blocks": 0,
            "discovery_ids": ["d0", "d1"],
            "held_out_ids": ["h0", "h1"],
            "negative_control_ids": ["n0"],
            "discovery_end": 100,
            "held_out_start": 200,
        },
        {"operation": "control_results", "slot": 0, "target": "art-p-0", "predicate": pred, **ctrl_base},
        {"operation": "control_results", "slot": 4, "target": "probe-p", "predicate": pred, **ctrl_base},
    ]
    x_events: list[dict[str, Any]] = [
        {
            "operation": "freeform_admit",
            "slot": 0,
            "artifact": "freeform-x-0",
            "predicate": pred,
            "effect": freeform_effect,
        },
        {"operation": "control_results", "slot": 4, "target": "probe-x", "predicate": pred, **ctrl_base},
    ]
    return p_events, x_events


def test_observer_reports_failed_verifications_rejects_tampered_traces_and_ignores_stale_editions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    observer_trust: Path,  # noqa: F811
    p_inputs: Any,  # noqa: F811
) -> None:
    binding, rows, sealed = p_inputs
    pred = {"condition": "A", "outcome": "B", "scope": "C"}
    slots: list[dict[str, Any] | None] = [
        dict(predicate=pred, tier="verified", confidence_lower=0.91, coverage=0.8),
        None,
        None,
        None,
    ]
    commit = digest(rows)
    key = tmp_path / "observer"

    def _run_observer(
        subdir: str,
        *,
        accepted: bool = True,
        holm_passed: bool = True,
        freeform_effect: str = "admitted",
        malformed_controls: bool = False,
        tamper_trace_event: bool = False,
        include_stale_edition: bool = False,
        omit_binding_field: bool = False,
        omit_engine_record: bool = False,
        observer_key: Path = key,
    ) -> tuple[Path, Path]:
        trace_dir = tmp_path / f"traces-{subdir}"
        trace_dir.mkdir(parents=True, exist_ok=True)
        archive_dir = tmp_path / f"archive-{subdir}"
        p_events, x_events = _sample_p_events(
            pred, accepted=accepted, holm_passed=holm_passed, freeform_effect=freeform_effect
        )
        if malformed_controls:
            p_events[-1]["flip_passed"] = "false"
        p_trace_events = [dict(ev) for ev in p_events]
        if tamper_trace_event:
            p_trace_events[1]["history"] = "tampered-history"
        p_trace: dict[str, Any] = {
            "suite": "P",
            "edition": binding.edition,
            "package_sha256": binding.package_sha256,
            "adapter": "p-public-v2",
            "cluster": "c",
            "noise": "scenario",
            "arm": "P",
            "principal": "principal-p",
            "scope": "/u/principal-p/",
            "slots": slots,
            "events": p_trace_events,
        }
        x_trace: dict[str, Any] = {
            "suite": "P",
            "edition": binding.edition,
            "package_sha256": binding.package_sha256,
            "adapter": "p-public-v2",
            "cluster": "c",
            "noise": "scenario",
            "arm": "X-freeform",
            "principal": "principal-x",
            "scope": "/u/principal-x/",
            "slots": slots,
            "events": x_events,
        }
        if omit_binding_field:
            p_trace.pop("package_sha256")
        (trace_dir / "principal-p.json").write_bytes(canonical_json(p_trace))
        (trace_dir / "principal-x.json").write_bytes(canonical_json(x_trace))
        if include_stale_edition:
            stale = {**p_trace, "edition": "stale_edition_v0", "package_sha256": "f" * 64, "principal": "stale-p"}
            (trace_dir / "stale-p.json").write_bytes(canonical_json(stale))
        engine_records: dict[str, list[bytes]] = {
            "principal-p": [canonical_json(ev) for ev in p_events],
            "principal-x": [canonical_json(ev) for ev in x_events],
        }
        if omit_engine_record:
            engine_records.pop("principal-p")
        out_json, out_sig, _ = sign_execution_audit(
            binding=binding,
            commitment=commit,
            trace_dir=trace_dir,
            archive_dir=archive_dir,
            observer_key=observer_key,
            observer_allowed_signers=observer_trust,
            engine_records=engine_records,
        )
        return out_json, out_sig

    # 1. Positive control + stale trace from another edition in the same directory is ignored.
    ok_json, ok_sig = _run_observer("ok", include_stale_edition=True)
    report = score_committed_payloads(
        canonical_json(rows),
        sealed,
        binding,
        commit,
        execution=SignedExecution(ok_json.read_bytes(), ok_sig, observer_trust),
    )
    assert report["joint_admission"]["both"] == 1

    # A duplicate invocation returns the verified archive without consulting a replacement key.
    original_json = ok_json.read_bytes()
    original_sig = ok_sig.read_bytes()
    same_json, same_sig = _run_observer("ok", observer_key=tmp_path / "missing-observer-key")
    assert same_json.read_bytes() == original_json
    assert same_sig.read_bytes() == original_sig

    # Conflicting observations cannot replace the audit for an existing commitment.
    with pytest.raises(ValueError, match="conflicting_execution_archive"):
        _run_observer("ok", accepted=False, holm_passed=False)
    assert (ok_json.read_bytes(), ok_sig.read_bytes()) == (original_json, original_sig)

    # If the writer stopped between the two installs, a retry authenticates the retained signature.
    ok_json.unlink()
    _run_observer("ok", observer_key=tmp_path / "missing-observer-key")
    assert (ok_json.read_bytes(), ok_sig.read_bytes()) == (original_json, original_sig)

    # A signing failure leaves a fresh archive unpublished.
    failed_archive = tmp_path / "archive-signing-failure"
    original_run = subprocess.run

    def fail_signing(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.CalledProcessError(1, args[0])

    monkeypatch.setattr(subprocess, "run", fail_signing)
    with pytest.raises(subprocess.CalledProcessError):
        _run_observer("signing-failure")
    assert not (failed_archive / f"{commit}.json").exists()
    assert not (failed_archive / f"{commit}.json.sig").exists()
    monkeypatch.setattr(subprocess, "run", original_run)

    # 2. Negative control: accepted=False on a verified-tier slot emits effect="refused" and scorer rejects it.
    ref_json, ref_sig = _run_observer("refused", accepted=False, holm_passed=False)
    ref_audit = ExecutionAudit.model_validate_json(ref_json.read_bytes())
    p_audit = next(a for a in ref_audit.arms if a.arm == "P")
    assert p_audit.slots[0].verification.receipt.effect == "refused"
    assert p_audit.slots[0].verification.per_look_holm.effect == "failed"
    with pytest.raises(ValueError, match="invalid_qualified_verification"):
        score_committed_payloads(
            canonical_json(rows),
            sealed,
            binding,
            commit,
            execution=SignedExecution(ref_json.read_bytes(), ref_sig, observer_trust),
        )

    # 3. Negative control: holm_passed=False emits effect="failed" and scorer rejects it.
    holm_json, holm_sig = _run_observer("holm-fail", accepted=True, holm_passed=False)
    with pytest.raises(ValueError, match="invalid_qualified_verification"):
        score_committed_payloads(
            canonical_json(rows),
            sealed,
            binding,
            commit,
            execution=SignedExecution(holm_json.read_bytes(), holm_sig, observer_trust),
        )

    # 4. Negative control: freeform_admit with effect="refused" is faithfully emitted and rejected by scorer.
    ff_json, ff_sig = _run_observer("ff-refused", freeform_effect="refused")
    with pytest.raises(ValueError, match="invalid_freeform_admission"):
        score_committed_payloads(
            canonical_json(rows),
            sealed,
            binding,
            commit,
            execution=SignedExecution(ff_json.read_bytes(), ff_sig, observer_trust),
        )

    # 5. Negative control: altered publisher event evidence with unchanged committed slots is refused before signing.
    with pytest.raises(ValueError, match="engine_record_trace_conflict"):
        _run_observer("tampered", tamper_trace_event=True)

    with pytest.raises(ValueError, match="invalid_control_outcome"):
        _run_observer("malformed-control", malformed_controls=True)

    # 6. Negative control: missing engine record or missing trace edition/package binding is refused.
    with pytest.raises(ValueError, match="missing_engine_record_for_principal"):
        _run_observer("no-engine", omit_engine_record=True)
    with pytest.raises(ValueError, match="missing_trace_binding"):
        _run_observer("no-binding", omit_binding_field=True)

    # 7. Publisher refuses to reuse a non-empty edition observer trace directory.
    base_dir = tmp_path / "pub-traces"
    monkeypatch.setenv("W5_OBSERVER_TRACE_DIR", str(base_dir))
    with _reserve_observer_trace_dir(binding.package_sha256, "P"):
        (base_dir / f"{binding.package_sha256}-P" / "prior.json").write_text("{}", encoding="utf-8")
    with (
        pytest.raises(ValueError, match="non_empty_observer_trace_directory"),
        _reserve_observer_trace_dir(binding.package_sha256, "P"),
    ):
        pytest.fail("existing scope was accepted")


def test_user_observer_requires_a_completed_or_suppressed_reflection_in_the_recorded_scope() -> None:
    trace = {
        "principal": "user-a",
        "scope": "/u/user-a/",
        "arm": "P-10",
        "cluster": "cluster-a",
        "noise": "consistent",
        "rows": [{} for _ in range(60)] + [{"snapshots": []}],
    }
    cycle = {"number": 1, "outcome": "suppressed", "rederived_id": None}
    record = {"artifact_id": "a", "predicate": "preference.context_2.blue", "scope": trace["scope"], "cycles": [cycle]}
    assert _build_u_arm(trace, [canonical_json(record)]).correction[-1].effect == "suppressed"
    for outcome, artifact in (("failed", None), ("completed", None), ("suppressed", "b")):
        conflicting = {**record, "cycles": [{**cycle, "outcome": outcome, "rederived_id": artifact}]}
        with pytest.raises(ValueError, match="invalid_reflection_outcome"):
            _build_u_arm(trace, [canonical_json(conflicting)])
    with pytest.raises(ValueError, match="correction_scope_mismatch"):
        _build_u_arm(trace, [canonical_json({**record, "scope": "/u/user-b/"})])


def test_committed_w5_artifacts_are_complete_and_reconciled() -> None:
    engine_root = Path(__file__).resolve().parents[3]
    w5_dir = engine_root / "reports" / "w5"

    # 1. Live LLM development metering export and provider statement reconcile cryptographically.
    exp_bytes = (w5_dir / "dev_metering_export.json").read_bytes()
    stmt_bytes = (w5_dir / "dev_provider_statement.json").read_bytes()
    exp_sha = hashlib.sha256(exp_bytes).hexdigest()
    stmt_sha = hashlib.sha256(stmt_bytes).hexdigest()
    feas_doc = json.loads((w5_dir / "dev_feasibility_live_llm.json").read_text(encoding="utf-8"))
    assert feas_doc["export_sha256"] == exp_sha
    assert feas_doc["provider_statement_sha256"] == stmt_sha
    recomputed = analyze_dev_feasibility(
        exp_bytes,
        exp_sha,
        n_p=384,
        n_u=24,
        draws=2000,
        seed=5003,
        provider_statement=stmt_bytes,
    )
    assert feas_doc["feasibility"] == recomputed
    assert recomputed["budget"]["reconciliation"]["matched_attempts"] == 102

    # 2. Custody preflight, backup/restore drill, ledger chain, and release verification artifacts.
    preflight = json.loads((w5_dir / "custody_preflight.json").read_text(encoding="utf-8"))
    assert preflight["database_findings"] == []
    drill = json.loads((w5_dir / "custody_backup_restore_drill.json").read_text(encoding="utf-8"))
    assert drill["rollback_to_older_dump_refused_against_newer_checkpoint"] is True
    assert drill["duplicate_claim_refused_on_restore"] is True
    assert drill["ledger_verified_on_restore"] is True
    ledger = json.loads((w5_dir / "custody_ledger_verification.json").read_text(encoding="utf-8"))
    assert ledger["chain_verified"] is True
    assert ledger["terminal_sequence"] == 781
    release = json.loads((w5_dir / "release_verification.json").read_text(encoding="utf-8"))
    editions = {e["edition"] for e in release["enrollments"]}
    editions.add(release["suite_p_v2"]["enrollment"]["edition"])
    assert editions == {"own_P_prospective_v1", "own_P_prospective_v2", "own_U_prospective_v1"}

    # 3. Prospective G5 (v1 preserved + v2 success) and G5b (v1 success) gate reports.
    g5_v1 = json.loads((w5_dir / "g5_prospective_v1_underpowered_support.json").read_text(encoding="utf-8"))
    assert g5_v1["edition"] == "own_P_prospective_v1"
    assert g5_v1["decision"]["status"] == "inconclusive"

    g5 = json.loads((w5_dir / "g5_prospective_report.json").read_text(encoding="utf-8"))
    assert g5["edition"] == "own_P_prospective_v2"
    assert g5["decision"]["status"] == "success"
    assert g5["decision"]["statistical_success"] is True
    assert all(g5["decision"]["conditions"].values())

    g5b = json.loads((w5_dir / "g5b_prospective_report.json").read_text(encoding="utf-8"))
    assert g5b["edition"] == "own_U_prospective_v1"
    assert g5b["decision"]["status"] == "success"
    assert g5b["decision"]["statistical_success"] is True
    assert all(g5b["decision"]["conditions"].values())
    assert g5b["unavailable_metrics"] == []

    # 4. Development/engineering rehearsals on fixed IID G5 (N=512) and uniform 10% change G5b (N=24).
    g5_iid = json.loads((w5_dir / "g5_iid_rehearsal_n512.json").read_text(encoding="utf-8"))
    assert g5_iid["evidence_scope"] == "development_engineering_rehearsal"
    assert g5_iid["decision"]["release_authorized"] is False
    assert g5_iid["decision"]["status"] == "success"
    assert g5_iid["candidate_far"]["scenarios"] == 512
    assert g5_iid["candidate_far"]["ratio_upper"] <= 0.05
    assert g5_iid["rehearsal_notes"]["provider_attempts"] == g5_iid["rehearsal_notes"]["provider_receipts"] == 6980

    g5b_chg = json.loads((w5_dir / "g5b_change_rehearsal_n24.json").read_text(encoding="utf-8"))
    assert g5b_chg["evidence_scope"] == "development_engineering_rehearsal"
    assert g5b_chg["decision"]["release_authorized"] is False
    assert g5b_chg["decision"]["status"] == "success"
    assert g5b_chg["stale_contrast"]["interval"]["high"] <= 0.02
    assert g5b_chg["stale_rate_summary"]["change"]["total_stale"] == 24
    assert g5b_chg["unavailable_metrics"] == []


def test_contradiction_aware_adaptation_on_historical_rehearsal_schedule(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reproduce the fixed-schedule engineering control at d498600 using synthetic users."""
    from chronamind_cognition.facets import propose_facet
    from evaluation.pilot.semantic_adapters import Trace, score_user_trace, validate_budget_replay
    from evaluation.pilot.w5_gate_analysis import ARMS, MODEL_FORM_BUDGETS, analyze_g5b
    from evaluation.pilot.w5_sealed_scorer import ULabels
    from evaluation.pilot.w5_user_publisher import PublicUsers

    monkeypatch.setattr("evaluation.pilot.w5_prospective_generator._sample_change_turns", lambda *_: {4, 14, 24, 34})
    cohort = generate_u_edition("u_change_control", n_users=8, seed=20261203, observer_allowed_signers_sha256="d" * 64)
    pub = PublicUsers.model_validate_json(cohort.public_bytes)
    sealed = ULabels.model_validate_json(cohort.sealed_bytes)
    golds = {(g.user_id, g.noise): g for g in sealed.conditions}
    # Historical synthetic fixture: the fixed schedule labeled each changing observation's
    # own decision with its new policy, including that decision's stale and utility targets.
    for cond in pub.conditions:
        if cond.noise != "change":
            continue
        gold = golds[(cond.cluster, cond.noise)]
        previous: set[str] = set()
        snaps = []
        targets = dict(gold.form_targets)
        stale = dict(gold.stale_options)
        for snap, event in zip(gold.preferences.snapshots, cond.turns, strict=True):
            obs = read_observation(event.key, "/u/u/", event.text)
            assert obs and obs.value
            snaps.append(snap.model_copy(update={"preferences": {**snap.preferences, "pref_2": obs.value}}))
            if snap.time_point in targets:
                if targets[snap.time_point] != "silver":
                    targets[snap.time_point] = obs.value
                stale[snap.time_point] = tuple(previous - {obs.value})
            previous.add(obs.value)
        prefs = gold.preferences.model_copy(
            update=dict(snapshots=tuple(snaps), change_points={"pref_2": (4, 14, 32, 62)}, regime_switch=4)
        )
        golds[(cond.cluster, cond.noise)] = gold.model_copy(
            update=dict(preferences=prefs, form_targets=targets, stale_options=stale)
        )

    def _run_mode(*, contradiction_abstention: bool) -> dict[str, Any]:
        records = []
        trace_metrics = {}
        for cond in pub.conditions:
            gold = golds[(cond.cluster, cond.noise)]
            budgets: dict[str, Trace] = {}
            for arm in ARMS:
                model = arm in MODEL_FORM_BUDGETS
                baseline: dict[str, tuple[str, str]] = {}

                def _obs(ev: Any, _arm: str = arm, _base: dict[str, tuple[str, str]] = baseline) -> None:
                    it = read_observation(ev.key, "/u/u/", ev.text)
                    if it and it.value is not None:
                        if _arm == "X-static":
                            _base.setdefault(it.slot, (it.value, ev.key))
                        elif _arm == "X-asserted-only" and ev.text.startswith("I prefer the "):
                            _base[it.slot] = (it.value, ev.key)

                for ev in cond.archive():
                    _obs(ev)
                opt_vals: dict[str, str] = {}
                opt_precs: dict[str, tuple[str, ...]] = {}
                for idx, h in enumerate(cond.history):
                    slot = f"context_{idx}"
                    items = [x for e in h.discovery if (x := read_observation(e.key, "/u/u/", e.text)) is not None]
                    cand = propose_facet(items, scope="/u/u/", slot=slot)
                    if cand is not None:
                        opt_vals[slot] = cand.predicate.value
                        opt_precs[slot] = tuple(sorted(cand.sources))
                c2_obs = []
                latest_val: str | None = None
                used = 0
                choices, recs, sups, snaps = [], [], [], []
                for i, ev in enumerate(cond.turns):
                    step = i if i < 20 else 20 + 3 * (i - 20)
                    prefs = {k: v for k, (v, _) in baseline.items()}
                    if model:
                        prefs.update(opt_vals)
                        if latest_val is not None:
                            prefs["context_2"] = latest_val
                    snaps.append(
                        {
                            "time_point": step,
                            "preferences": {k.replace("context_", "pref_"): v for k, v in prefs.items()},
                        }
                    )
                    if i >= 20:
                        slot = f"context_{i % 2}"
                        form = prefs.get("context_2")
                        if model and used >= MODEL_FORM_BUDGETS[arm]:
                            form = None
                        used += form is not None
                        if model:
                            offered = opt_vals.get(slot)
                            precs = list(opt_precs.get(slot, ()))
                        else:
                            b = baseline.get(slot)
                            offered = b[0] if b else None
                            precs = [b[1]] if b else []
                        choices.append({"time": step, "action": form or "silver", "personalized": form is not None})
                        recs.append({"time": step + 1, "action": offered, "personalized": offered is not None})
                        sups.append({"time": step + 2, "precedents": precs or None, "personalized": bool(precs)})
                    parsed = read_observation(ev.key, "/u/u/", ev.text)
                    if parsed is not None and parsed.slot == "context_2":
                        c2_obs.append(parsed)
                    _obs(ev)
                    if model and 19 <= i < 39:
                        window = c2_obs[-5:]
                        if contradiction_abstention:
                            tail = window[-1].value
                            streak = []
                            for item in reversed(window):
                                if item.value == tail:
                                    streak.append(item)
                                else:
                                    break
                            streak.reverse()
                            if len(streak) < 2:
                                latest_val = None
                            else:
                                cand = propose_facet(streak, scope="/u/u/", slot="context_2")
                                latest_val = cand.predicate.value if cand else None
                        else:
                            cand = propose_facet(window, scope="/u/u/", slot="context_2")
                            latest_val = cand.predicate.value if cand else None
                trace = Trace.model_validate_json(
                    json.dumps(
                        {
                            "user_id": cond.cluster,
                            "arm": arm,
                            "noise": cond.noise,
                            "choices": choices,
                            "recommendations": recs,
                            "support": sups,
                            "snapshots": snaps,
                            "dissent_targeted": model,
                            "reflection_rederived": [True] * 7 if arm == "X-nosticky" else [False] * 7,
                            "lift_evidence": False,
                        }
                    )
                )
                if arm.startswith("P-"):
                    budgets[arm] = trace
                rec, met = score_user_trace(trace, gold)
                records.append(rec)
                trace_metrics[(cond.cluster, cond.noise, arm)] = met
            for arm_name in ("P-0", "P-5"):
                validate_budget_replay(budgets[arm_name], budgets["P-10"])
        return analyze_g5b(sealed.roster, records, sign_exchangeable=True, trace_metrics=trace_metrics)

    lagging = _run_mode(contradiction_abstention=False)
    assert lagging["decision"]["status"] == "adverse"
    assert lagging["decision"]["adverse"] == ["UM4"]
    assert lagging["stale_contrast"]["estimate"] == pytest.approx(0.06)

    adapted = _run_mode(contradiction_abstention=True)
    assert adapted["decision"]["status"] == "success"
    assert adapted["decision"]["statistical_success"] is True
    assert adapted["stale_contrast"]["estimate"] == pytest.approx(0.02)
    assert adapted["stale_contrast"]["interval"]["high"] <= 0.02

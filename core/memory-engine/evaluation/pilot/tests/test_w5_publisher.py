"""Invented-only boundary tests for the signed publisher command."""

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError
from tokenizers import Tokenizer
from tokenizers.pre_tokenizers import Whitespace

from evaluation.harness.config import canonical_json
from evaluation.pilot import w5_publisher as publisher
from evaluation.pilot import w5_user_publisher as user_adapter
from evaluation.pilot.tests.test_w5_pattern_publisher import plan
from evaluation.pilot.tests.test_w5_release_package import _package, _sign
from evaluation.pilot.w5_gate_analysis import ARMS, NOISE
from evaluation.pilot.w5_release_package import (
    EnrollmentMetadata,
    ReleaseMetadata,
    _custody_bytes,
    _owner_bytes,
    _review_bytes,
    verify_release_package,
)


def config(root: Path) -> publisher.PublisherConfig:
    db = dict(host="db.invalid", port=5432, database="engine", login="engine_login")
    method = dict(id="invented", version="1", params_hash="a" * 64)
    return publisher.PublisherConfig.model_validate(
        dict(
            version=1,
            adapter="u-public-v1",
            edition="invented",
            custody_authority="https://custody.invalid/",
            custody=dict(db, database="custody", login="publisher"),
            engine=db,
            engine_schema="engine",
            engine_role="runtime",
            provider="invented",
            endpoints=("https://model.invalid/",),
            ca_sha256="b" * 64,
            queue_directory=str(root),
            roster=("u2", "u1"),
            methods=dict(form=method, option=method, probe=method),
            max_public_calls_per_arm=1000,
            max_seconds_per_arm=60,
            max_provider_calls=0,
        )
    )


def public(cfg: publisher.PublisherConfig) -> dict:
    base = datetime(2020, 1, 1, tzinfo=UTC)

    def event(key: str, i: int) -> dict:
        return dict(key=key, time=(base + timedelta(days=i)).isoformat(), text="Invented visible utterance.")

    histories = [
        dict(discovery=[event(f"d{i}", 0)], held_out=[event(f"h{i}", 1)], controls=[event(f"c{i}", 2)])
        for i in range(2)
    ]
    turns = [event(f"t{i}", 10 + i) for i in range(40)]
    return dict(
        version=1,
        suite="U",
        edition=cfg.edition,
        conditions=[dict(cluster=u, noise=n, history=histories, turns=turns) for u in cfg.roster for n in NOISE],
    )


def enrollment(cfg: publisher.PublisherConfig) -> EnrollmentMetadata:
    count, grid = publisher.grid_binding(cfg)
    now = datetime.now(UTC)
    return EnrollmentMetadata.model_validate(
        dict(
            split_gate_sha256="1" * 64,
            suite="U",
            edition=cfg.edition,
            package_sha256="2" * 64,
            public_sha256="3" * 64,
            sealed_sha256="4" * 64,
            grid_count=count,
            grid_sha256=grid,
            publisher_login=cfg.custody.login,
            scorer_login="separate",
            opens_at=now - timedelta(hours=1),
            closes_at=now + timedelta(hours=1),
            provider=cfg.provider,
            endpoints=cfg.endpoints,
            custody_authority=cfg.custody_authority,
            immutable_revision="5" * 40,
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", ["u-public-v1", "u-public-v2", "u-public-v3"])
@pytest.mark.parametrize("arm", ["P-0", "P-5", "P-10", "X-nosticky"])
async def test_signed_adapter_selects_causal_form_policy(tmp_path, monkeypatch, adapter, arm) -> None:
    cfg = publisher.PublisherConfig.model_validate({**config(tmp_path).model_dump(), "adapter": adapter})
    raw = public(cfg)["conditions"][0]
    for i, event in enumerate(raw["turns"]):
        color = "blue" if i < 21 else "amber"
        if adapter == "u-public-v3" and 23 <= i <= 28:
            color = ("blue", "amber", "green", "red", "offpolicy", "amber")[i - 23]
        event["text"] = f"For context_2, I went with action_2_{color}."
    case = publisher.Condition.model_validate_json(json.dumps(raw))
    caller = SimpleNamespace(principal="invented", write_scope="/u/invented/")
    run = SimpleNamespace(user=caller, agent=caller, engine=object())
    monkeypatch.setattr(publisher, "public_arm", lambda *args: nullcontext(run))
    monkeypatch.setattr(user_adapter, "ingest", AsyncMock(side_effect=lambda engine, user, turn: turn.key))
    monkeypatch.setattr(user_adapter, "_qualify_option", AsyncMock(return_value={}))
    monkeypatch.setattr(user_adapter, "recommend_option", AsyncMock(return_value=None))
    monkeypatch.setattr(user_adapter, "probe", AsyncMock(return_value=None))
    evidence = []
    supports = []

    async def infer(engine, agent, *, scope, slot, source_ids, method):
        supports.append(tuple(source_ids))
        values = [case.turns[int(key[1:])].text.split("_")[-1].rstrip(".") for key in source_ids]
        value = max(values, key=values.count)
        target = source_ids[-1]
        evidence.append(SimpleNamespace(artifact_id=target, semantic_slot=f"preference.context_2.{value}"))
        return user_adapter.Receipt(target, "inferred", case.turns[0].time)

    async def context(engine, agent, *, scope, use):
        return evidence if use == "form" else []

    monkeypatch.setattr(user_adapter, "infer_facet", infer)
    monkeypatch.setattr(user_adapter, "personalization_context", context)
    rows = await publisher.execute(cfg, {}, "invented", case, arm, tmp_path, closes_at=case.turns[-1].time)
    summary = rows[60]
    assert isinstance(summary, dict)
    snapshots = summary["snapshots"]
    expected = {
        "u-public-v1": ["blue", "blue", "blue", "blue", "amber"],
        "u-public-v2": ["blue", "blue", None, "amber", "amber"],
        "u-public-v3": ["blue", "blue", None, "amber", None],
    }
    assert [s["preferences"].get("pref_2") for s in snapshots[20:25]] == expected[adapter]
    forms = rows[:60:3]
    assert sum(isinstance(row, dict) and row["personalized"] for row in forms) == user_adapter.MODEL_FORM_BUDGETS[arm]
    if arm != "P-0":
        assert rows[6] == (
            {"action": "blue", "personalized": True}
            if adapter == "u-public-v1"
            else {"action": "silver", "personalized": False}
        )
    if adapter == "u-public-v1":
        assert supports[2] == ("t17", "t18", "t19", "t20", "t21")
    elif adapter == "u-public-v2":
        assert supports[2] == ("t21", "t22")
    else:
        assert ("t20", "t21", "t22") in supports
        assert ("t22", "t23", "t24") in supports
        assert [s["preferences"].get("pref_2") for s in snapshots[24:31]] == [
            None,
            "amber",
            None,
            None,
            None,
            None,
            "amber",
        ]


def test_public_grid_matches_signed_order_and_scorer_ids(tmp_path, monkeypatch) -> None:
    from evaluation.pilot.w5_sealed_scorer import decision_id

    cfg = config(tmp_path)
    e = enrollment(cfg)
    binding = publisher.PartitionBinding(e.suite, e.edition, e.package_sha256, e.public_sha256, e.sealed_sha256)
    adapter = AsyncMock(return_value=[None] * 68)
    monkeypatch.setattr(publisher, "execute", adapter)
    rows = list(
        publisher.predictions(canonical_json(public(cfg)), cfg, {}, e.package_sha256, e.closes_at, directory=tmp_path)
    )
    ids = [decision_id(binding, u, n, a, i) for u in cfg.roster for n in NOISE for a in ARMS for i in range(20, 88)]
    assert adapter.await_count == len(cfg.roster) * len(NOISE) * len(ARMS)
    assert [r["id"] for r in rows] == ids
    assert len(rows) == e.grid_count
    assert (
        sha256(b"".join(str(len(i.encode())).encode() + b":" + i.encode() for i in ids)).hexdigest() == e.grid_sha256
    )


@pytest.mark.parametrize(
    "alteration",
    ("reordered", "missing", "extra", "gold", "precomputed", "different_edition", "duplicate_key", "future_history"),
)
def test_public_schema_and_roster_are_checked_before_execution(tmp_path, monkeypatch, alteration) -> None:
    cfg = config(tmp_path)
    payload = public(cfg)
    conditions = payload["conditions"]
    if alteration == "reordered":
        conditions.reverse()
    elif alteration == "missing":
        conditions.pop()
    elif alteration == "extra":
        conditions.append(conditions[0])
    elif alteration == "gold":
        conditions[0]["turns"][0]["preferred_action"] = "invented"
    elif alteration == "precomputed":
        conditions[0]["decisions"] = []
    elif alteration == "different_edition":
        payload["edition"] = "other"
    elif alteration == "duplicate_key":
        conditions[0]["turns"][0]["key"] = "h0"
    else:
        conditions[0]["history"][0]["controls"][0]["time"] = "2030-01-01T00:00:00Z"
    adapter = AsyncMock()
    monkeypatch.setattr(publisher, "execute", adapter)
    with pytest.raises((ValueError, ValidationError)):
        list(
            publisher.predictions(
                canonical_json(payload), cfg, {}, "2" * 64, enrollment(cfg).closes_at, directory=tmp_path
            )
        )
    adapter.assert_not_awaited()
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_engine_call_budget_counts_failures_and_refuses_another_principal() -> None:
    engine = Mock(call=AsyncMock(side_effect=ValueError("engine failure")))
    limited = publisher.LimitedEngine(engine, "one", 1, Mock())
    with pytest.raises(ValueError, match="arm_budget_or_principal_violation"):
        await limited.call(Mock(principal="other"), "query", {})
    engine.call.assert_not_awaited()
    with pytest.raises(ValueError, match="engine failure"):
        await limited.call(Mock(principal="one"), "query", {})
    with pytest.raises(ValueError, match="arm_budget_or_principal_violation"):
        await limited.call(Mock(principal="one"), "query", {})
    engine.call.assert_awaited_once()


@pytest.mark.parametrize(
    ("selected", "defect"),
    [
        ("U", None),
        ("U", "legacy_p"),
        ("P", None),
        *(
            ("P", field)
            for field in (
                "calls",
                "input_tokens",
                "output_tokens",
                "cost_usd",
                "engine_calls",
                "missing_schedule",
                "group_limit",
                "attempt_ceiling",
                "serialized_score",
            )
        ),
    ],
)
def test_publisher_validates_schedule_from_the_signed_revision(
    tmp_path, selected, defect, monkeypatch, capsys
) -> None:
    metadata, trust, payload = _package(tmp_path)
    repo = tmp_path / "repo"
    signed = ReleaseMetadata.model_validate_json(metadata.read_bytes())
    suite = next(s for s in payload.suites if s.suite == selected)
    ca = b"invented CA bytes"
    (trust / "postgres-ca.pem").write_bytes(ca)
    fixture = config(tmp_path)
    cfg = fixture.model_copy(
        update=dict(
            edition=suite.edition,
            custody_authority=payload.custody_authority,
            provider=payload.provider,
            endpoints=payload.endpoints,
            ca_sha256=sha256(ca).hexdigest(),
            custody=fixture.custody.model_copy(update={"login": suite.publisher_login}),
        )
    )
    if selected == "P":
        model = plan(trust)
        model = model.model_copy(
            update={"budget": model.budget.model_copy(update={"calls": 4, "input_tokens": 80, "output_tokens": 30})}
        )
        endpoints = (model.completion_url, model.embedding_url)
        payload = payload.model_copy(update={"endpoints": endpoints})
        shared = cfg.model_dump(exclude={"adapter", "methods", "max_provider_calls", "endpoints"})
        cfg = publisher.PatternConfig(
            **shared,
            adapter="p-public-v1",
            schedule=publisher.PatternSchedule(
                discovery_passages=2,
                proposal_groups=1,
                escaped_bytes_per_discovery_passage=64,
                tokens_per_discovery_passage=5,
                support_passages=48,
                held_passages=160,
                control_passages=12,
            ),
            model=model,
            endpoints=endpoints,
            method=cfg.methods.form,
            probe_predicate=publisher.Predicate(context="the lamp flashes", outcome="the fan stops"),
        )
        raw = publisher.JointConfig(version=2, P=cfg, U=fixture).model_dump_json().encode()
    else:
        if defect is None:
            cfg = cfg.model_copy(update={"adapter": "u-public-v3"})
        raw = cfg.model_dump_json().encode()
    if defect == "legacy_p":
        raw = canonical_json(
            {"version": 2, "P": {"adapter": "p-public-v1", "model": {"budget": {"calls": 2}}}, "U": json.loads(raw)}
        )
    if selected == "P" and defect:
        document = json.loads(raw)
        p = document["P"]
        budget = p["model"]["budget"]
        if defect == "engine_calls":
            p["max_public_calls_per_arm"] = 1
        elif defect == "missing_schedule":
            del p["schedule"]
        elif defect == "group_limit":
            p["schedule"]["discovery_passages"] = 4
        elif defect == "attempt_ceiling":
            budget["calls"] = 33
        elif defect == "serialized_score":
            p["schedule"].update(escaped_bytes_per_discovery_passage=12, tokens_per_discovery_passage=2)
            tokenizer = Tokenizer.from_file(str(trust / "p-tokenizer.json"))
            tokenizer.pre_tokenizer = Whitespace()
            contents = tokenizer.to_str().encode()
            (trust / "p-tokenizer.json").write_bytes(contents)
            p["model"].update(
                tokenizer_sha256=sha256(contents).hexdigest(),
                score_prompt=" ".join(["review"] * 38),
                max_input_tokens_per_attempt=64,
                max_output_tokens=32,
            )
            budget.update(calls=4, input_tokens=256, output_tokens=96)
        else:
            budget[defect] = {"calls": 2, "input_tokens": 79, "output_tokens": 29, "cost_usd": "0.000001"}[defect]
        raw = canonical_json(document)
    count, grid = publisher.grid_binding(cfg)
    (repo / "config.txt").write_bytes(raw)

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("add", "config.txt")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Bind publisher config")
    for artifact in (payload.protocol, payload.config, payload.freeze, payload.scorer):
        git("tag", "-f", artifact.tag)
    payload = payload.model_copy(
        update=dict(
            immutable_revision=git("rev-parse", "HEAD"),
            config=payload.config.model_copy(update={"sha256": sha256(raw).hexdigest()}),
            suites=tuple(
                s.model_copy(update={"grid_count": count, "grid_sha256": grid}) if s.suite == selected else s
                for s in payload.suites
            ),
        )
    )
    for s in payload.suites:
        _sign(_custody_bytes(payload, s), str(trust / "custodian"), tmp_path / f"{s.suite}.custodian.sig")
    for review in signed.reviewers:
        _sign(_review_bytes(payload, review), str(trust / review.identity), tmp_path / review.signature_path)
    for owner in signed.owner_authorizations:
        _sign(_owner_bytes(payload, owner), str(trust / "project_owner"), tmp_path / owner.signature_path)
    digest = sha256(canonical_json(payload.model_dump(mode="json"))).hexdigest()
    metadata.write_text(signed.model_copy(update=dict(payload=payload, package_sha256=digest)).model_dump_json())
    (verified,) = verify_release_package(metadata, trust, repo, selected_suite=selected)
    if selected == "P" and defect:
        # Real signature and config verification, with only the fixture checkout location redirected.
        monkeypatch.setattr(publisher, "__file__", str(repo / "core/memory-engine/evaluation/pilot/w5_publisher.py"))
        monkeypatch.setenv("W5_PUBLISHER_TRUST_ROOT", str(trust))
        monkeypatch.setenv("W5_ENGINE_PASSWORD", "invented")
        if defect == "serialized_score":
            parsed = publisher.load_config(metadata, trust, repo, verified)
            assert isinstance(parsed, publisher.PatternConfig)
            with pytest.raises(ValueError, match="serialized_p_request_exceeds_input_cap"):
                parsed.verified_tokenizer(trust)
        else:
            with pytest.raises(ValueError):
                publisher.load_config(metadata, trust, repo, verified)
        connect = Mock()
        claim = Mock()
        monkeypatch.setattr(publisher.psycopg, "connect", connect)
        monkeypatch.setattr(publisher, "run_publisher", claim)
        with pytest.raises(SystemExit):
            publisher.main([str(metadata), "--suite", "P", "--edition", cfg.edition, "--confirm-package", digest])
        connect.assert_not_called()
        claim.assert_not_called()
        if defect == "serialized_score":
            assert "config_binding, serialized_p_request_exceeds_input_cap" in capsys.readouterr().err
        assert not (tmp_path / f"{digest}-P").exists()
        return
    assert publisher.load_config(metadata, trust, repo, verified) == cfg
    for wrong_roster in (cfg.roster + ("extra-cluster",), ("wrong-cluster", *cfg.roster[1:])):
        count, grid = publisher.grid_binding(cfg.model_copy(update={"roster": wrong_roster}))
        mismatched = verified.model_copy(update={"grid_count": count, "grid_sha256": grid})
        with pytest.raises(ValueError, match="publisher_envelope_mismatch"):
            publisher.load_config(metadata, trust, repo, mismatched)
    (trust / "postgres-ca.pem").write_bytes(ca + b"changed")
    with pytest.raises(ValueError, match="publisher_envelope_mismatch"):
        publisher.load_config(metadata, trust, repo, verified)


def test_suite_directories_can_be_reserved_concurrently_once_each(tmp_path) -> None:
    cfg = config(tmp_path)

    def reserve(suite):
        binding = publisher.PartitionBinding(suite, "invented", "a" * 64, "b" * 64, "c" * 64)
        try:
            return publisher.reserve_directory(cfg, binding).name
        except FileExistsError:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(reserve, ["P", "U"] * 4))
    assert sorted(p for p in outcomes if p) == ["a" * 64 + "-P", "a" * 64 + "-U"]
    assert outcomes.count(None) == 6


def test_config_bytes_must_still_match_the_verified_artifact(tmp_path) -> None:
    metadata, trust, _ = _package(tmp_path)
    repo = tmp_path / "repo"
    (e,) = verify_release_package(metadata, trust, repo, selected_suite="U")
    (repo / "config.txt").write_bytes(config(tmp_path).model_dump_json().encode())
    with pytest.raises(ValueError, match="verified_config_changed"):
        publisher.load_config(metadata, trust, repo, e)


@pytest.mark.parametrize("case", ("ok", "wrong_confirmation", "expired", "wrong_suite", "linked_trace_root"))
def test_cli_connects_only_after_verification_and_confirmation(tmp_path, monkeypatch, capsys, case) -> None:
    cfg = config(tmp_path)
    e = enrollment(cfg)
    if case == "expired":
        e = e.model_copy(update={"closes_at": datetime.now(UTC) - timedelta(seconds=1)})
    verifier = Mock(return_value=(e,))
    connect = Mock(return_value=nullcontext("publisher connection"))

    def custody_claim(conn, binding, predict) -> str:
        assert (tmp_path / f"{binding.package_sha256}-{binding.suite}").is_dir()
        return "9" * 64

    claim = Mock(side_effect=custody_claim)
    for k in tuple(publisher.os.environ):
        if k.startswith("PG"):
            monkeypatch.delenv(k)
    for k, v in [
        ("W5_PUBLISHER_TRUST_ROOT", str(tmp_path)),
        ("W5_ENGINE_PASSWORD", "invented"),
        ("W5_PUBLISHER_PASSWORD", "invented"),
    ]:
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(publisher, "verify_release_package", verifier)
    monkeypatch.setattr(publisher, "load_config", Mock(return_value=cfg))
    monkeypatch.setattr(publisher.psycopg, "connect", connect)
    monkeypatch.setattr(publisher, "run_publisher", claim)
    suite = "P" if case == "wrong_suite" else "U"
    args = [
        "metadata",
        "--suite",
        suite,
        "--edition",
        e.edition,
        "--confirm-package",
        "bad" if case == "wrong_confirmation" else e.package_sha256,
    ]
    if case == "linked_trace_root":
        root = tmp_path / "private-invented-root"
        root.symlink_to(tmp_path, target_is_directory=True)
        monkeypatch.setenv("W5_OBSERVER_TRACE_DIR", str(root))
        with pytest.raises(SystemExit):
            publisher.main(args)
        message = capsys.readouterr().err
        assert "workspace_reservation, invalid_observer_trace_directory" in message
        assert str(tmp_path) not in message
        claim.assert_not_called()
        assert not (tmp_path / f"{e.package_sha256}-U").exists()
    elif case == "ok":
        assert publisher.main(args) == 0
        claim.assert_called_once()
        assert (tmp_path / f"{e.package_sha256}-U").is_dir()
        with pytest.raises(SystemExit):
            publisher.main(args)
        claim.assert_called_once()
        assert connect.call_args.kwargs["user"] == e.publisher_login
        assert verifier.call_args.kwargs == {"selected_suite": "U"}
    else:
        with pytest.raises(SystemExit):
            publisher.main(args)
        connect.assert_not_called()
        claim.assert_not_called()

"""Drive the publisher's bound engine adapter against an invented timeline."""

import json
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from custom_memory_engine.api.artifacts import ArtifactStats
from custom_memory_engine.api.entry import EntryError
from custom_memory_engine.api.runtime import DbTargets, Receipt
from evaluation.harness.config import canonical_json
from evaluation.pilot.tests.test_w5_sealed_scorer import (
    digest,
    invented_observations,
    observer_trust,  # noqa: F401
    scored,  # noqa: F401
    signer,  # noqa: F401
    u_inputs,  # noqa: F401
)
from evaluation.pilot.w5_gate_analysis import ARMS
from evaluation.pilot.w5_public_personalization import archive
from evaluation.pilot.w5_publisher import PublisherConfig, execute
from evaluation.pilot.w5_user_publisher import Condition, Event, History, _qualify_option
from tests.integration.test_api_wiring_lifecycle_db import caller, database, world  # noqa: F401
from tests.integration.test_w5_public_personalization_db import events

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("noise", ["consistent", "violation"])
async def test_publisher_runs_all_arms_from_a_public_timeline(
    database,  # noqa: F811
    tmp_path: Path,
    noise,
    scored,  # noqa: F811
    u_inputs,  # noqa: F811
) -> None:
    full = {t.key: Event(**asdict(t)) for t in archive()}
    histories = []
    for slot in range(2):
        group = tuple(full[f"archive-{slot}-{i}"] for i in range(128))
        if slot == 0 and noise == "violation":
            # Four independent later weeks contradict the inferred historical preference.
            group = tuple(
                e.model_copy(update={"text": "For context_0, I went with action_0_green."}) if 40 <= i < 44 else e
                for i, e in enumerate(group)
            )
        histories.append(History(discovery=group[:40], held_out=group[40:120], controls=group[120:]))
    case = Condition(
        cluster="invented",
        noise=noise,
        history=(histories[0], histories[1]),
        turns=tuple(Event(**asdict(t)) for t in events("red", noise)),
    )
    async with world(database) as (_, engine, schema):
        assert isinstance(engine.resolver, DbTargets)
        methods = {}
        for key in ("option", "form", "probe"):
            digest = sha256(key.encode()).hexdigest()
            mid = await engine.call(
                caller("alice", admin=True),
                "register_method",
                {"name": key, "version": "1", "params_schema_hash": digest, "idempotency_key": key},
            )
            methods[key] = dict(id=str(mid), version="1", params_hash=digest)
        db = dict(host="db.invalid", port=5432, database="engine", login="engine_login")
        config = PublisherConfig.model_validate(
            dict(
                version=1,
                adapter="u-public-v1",
                edition="invented",
                custody_authority="https://custody.invalid/",
                custody=dict(db, database="custody", login="publisher"),
                engine=db,
                engine_schema=schema,
                engine_role=engine.resolver.runtime.role,
                provider="frozen",
                endpoints=("https://provider.invalid/",),
                ca_sha256="0" * 64,
                queue_directory=str(tmp_path),
                roster=("invented",),
                methods=methods,
                max_public_calls_per_arm=1200,
                max_seconds_per_arm=120,
                max_provider_calls=0,
            )
        )
        # Start every connection under the restricted role, including host witness inserts.
        connection = dict(
            conninfo=database[0].database_url.get_secret_value(),
            autocommit=True,
            options=f"-c role={engine.resolver.runtime.role}",
        )
        closes = datetime.now(UTC) + timedelta(hours=1)
        results: dict[str, list[Any]] = {
            arm: await execute(config, connection, "a" * 64, case, arm, tmp_path, closes_at=closes) for arm in ARMS
        }
        if noise == "consistent":
            # A scored decision precedes that turn's observation. After a switch, v2 abstains
            # once, then two new public witnesses must suffice for the real engine to re-infer.
            changed = case.model_copy(
                update={
                    "noise": "change",
                    "turns": tuple(
                        event
                        if i < 21
                        else event.model_copy(update={"text": "For context_2, I went with action_2_teal."})
                        for i, event in enumerate(case.turns)
                    ),
                }
            )
            v2 = config.model_copy(update={"adapter": "u-public-v2"})
            adapted = await execute(v2, connection, "b" * 64, changed, "P-10", tmp_path, closes_at=closes)
            assert adapted[3:12:3] == [
                {"action": "red", "personalized": True},
                {"action": "silver", "personalized": False},
                {"action": "teal", "personalized": True},
            ]
            transient = case.model_copy(update={"turns": (*case.turns[:21], changed.turns[21], *case.turns[22:])})
            v3 = config.model_copy(update={"adapter": "u-public-v3"})
            restored = await execute(v3, connection, "c" * 64, transient, "P-10", tmp_path, closes_at=closes)
            assert restored[3:12:3] == [
                {"action": "red", "personalized": True},
                {"action": "silver", "personalized": False},
                {"action": "red", "personalized": True},
            ]
            assert restored[-7:] == [False] * 7
    assert all(len(rows) == 68 for rows in results.values())
    assert [sum(r["personalized"] for r in results[arm][:60:3]) for arm in ("P-0", "P-5", "P-10")] == [0, 5, 10]
    assert results["P-10"][-7:] == [False] * 7
    assert results["X-nosticky"][-7:] == [True] * 7
    if noise == "consistent":
        assert {r["action"] for r in results["P-10"][1:60:3]} == {"blue", "amber"}
        assert all(r["precedents"] for r in results["P-10"][2:60:3])
    else:
        _assert_adverse_journals(tmp_path)
        assert results["P-10"][1:60:6] == [{"action": None, "personalized": False}] * 10
        assert results["P-10"][2:60:6] == [{"precedents": None, "personalized": False}] * 10
        assert all(row["action"] == "amber" for row in results["P-10"][4:60:6])
        _score_adverse_rows(results, noise, scored, u_inputs)
    assert results["P-10"][60]["snapshots"][-1]["preferences"]["pref_2"] == "red"


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionError(),
        EntryError("precondition_failed", "verification_control_invalid"),
        EntryError("internal_error", "admission_bound_unmet"),
        None,
    ],
)
async def test_option_verification_propagates_faults_and_requires_a_matching_receipt(monkeypatch, failure):
    now = datetime.now(UTC)
    discovery = Event(key="first", time=now, text="invented")
    later = Event(key="later", time=now + timedelta(days=7), text="invented")
    history = History(
        discovery=(discovery,), held_out=(later,), controls=(later.model_copy(update={"key": "control"}),)
    )
    target = Receipt("option", "inferred", now)
    monkeypatch.setattr("evaluation.pilot.w5_user_publisher.infer_facet", AsyncMock(return_value=target))
    stats = Mock(spec=ArtifactStats, artifact_id=target.id, support_ids=("first",))
    engine = Mock(call=AsyncMock(side_effect=[stats, failure or Receipt("different-option", "verified", now)]))
    with pytest.raises(type(failure) if failure is not None else ValueError) as caught:
        await _qualify_option(
            engine, caller("alice", "B"), 0, history, {k: k for k in ("first", "later", "control")}, {}
        )
    if failure is not None:
        assert caught.value is failure
    else:
        assert str(caught.value) == "unconfirmed_option_verification"


def _assert_adverse_journals(directory):
    for path in directory.glob("*.options.jsonl"):
        refused, verified = map(json.loads, path.read_text().splitlines())
        assert (refused["outcome"], refused["detail"]) == ("precondition_failed", "admission_bound_unmet")
        assert len(refused["verification"]["held_out_artifact_ids"]) == 80
        assert verified["outcome"] == "verified"
    assert len(list(directory.glob("*.options.jsonl"))) == 4


def _score_adverse_rows(results, noise, score, inputs):
    # One real public condition in a complete invented three-condition scoring grid.
    binding, grid, rubric = inputs
    gold = json.loads(rubric)
    condition = next(g for g in gold["conditions"] if g["noise"] == noise)
    condition["generic_fallbacks"] = dict.fromkeys(condition["generic_fallbacks"], "silver")
    rubric = canonical_json(gold)
    binding = replace(binding, sealed_sha256=sha256(rubric).hexdigest())
    arms = invented_observations(binding)
    for row in grid:
        _, _, _, level, arm, step = json.loads(row["id"])
        if level == noise:
            row["decision"] = results[arm][step - 20]
    for observed in arms:
        if observed["noise"] == noise:
            rows = results[observed["arm"]]
            if not rows[60]["dissent_targeted"]:
                observed["correction"] = []
            fields = {
                name: [dict(time=i + 20, **rows[i]) for i in range(offset, 60, 3)]
                for offset, name in enumerate(("choices", "recommendations", "support"))
            }
            observed["observed_outputs_sha256"] = digest(dict(**fields, snapshots=rows[60]["snapshots"]))
    report = score(binding, grid, rubric, arms)
    counts = next(row["counts"] for row in report["evidence"] if row["noise"] == noise and row["arm"] == "P-10")
    assert counts["recommendation_scheduled"] == counts["support_scheduled"] == 20
    assert counts["recommendation_abstentions"] == counts["support_abstentions"] == 10

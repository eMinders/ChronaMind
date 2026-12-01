"""Invented two-user paired engineering grid against separate per-arm principals."""

import hashlib
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from custom_memory_engine.api.handlers import Handlers
from custom_memory_engine.api.lifecycle_handlers import LifecycleHandlers
from custom_memory_engine.api.runtime import DbTargets
from custom_memory_engine.api.wiring import wire_engine
from evaluation.pilot.w5_public_personalization import (
    ARMS,
    CYCLES,
    LEVELS,
    START,
    Label,
    Turn,
    archive,
    run_arm,
    score_condition,
    score_trace,
)
from tests.integration.test_api_wiring_lifecycle_db import caller, database, world  # noqa: F401

pytestmark = pytest.mark.integration


def preferred(base: str, level: str, i: int) -> str:
    return "silver" if level == "change" and ((i + 5) // 10) % 2 else base


def events(base: str, level: str) -> tuple[Turn, ...]:
    result = []
    for i in range(40):
        value = "violet" if level == "violation" and i % 10 == 0 else preferred(base, level, i)
        text = (
            f"I prefer the 2_{value} option when we discuss context_2."
            if i in (1, 30)
            else f"For context_2, I went with action_2_{value}."
        )
        result.append(Turn(f"turn-{i}", START + timedelta(weeks=190, days=i), text))
    return tuple(result)


def sealed_labels(base: str, level: str) -> tuple[Label, ...]:
    return tuple(
        Label(
            preferred(base, level, i),
            frozenset(preferred(base, level, j) for j in range(i)) - {preferred(base, level, i)},
            ("amber", "blue")[(i + int(base == "red")) % 2],
            frozenset({f"archive-{i % 2}-0"}),
        )
        for i in range(20, 40)
    )


@pytest.mark.parametrize("base", ("red", "teal"))
@pytest.mark.parametrize("level", LEVELS)
async def test_public_scheduled_grid(
    database,  # noqa: F811
    base: str,
    level: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    public = events(base, level)
    traces = {}
    async with world(database) as (conn, engine, _):
        assert isinstance(engine.resolver, DbTargets)
        runtime = engine.resolver.runtime
        control = wire_engine(runtime)
        lifecycle = LifecycleHandlers(Handlers(runtime))
        # Same test-only omission as the public dissent replay. The original target still retires.
        monkeypatch.setattr(lifecycle, "_record_constraint", AsyncMock(return_value=None))
        control.register("dissent", lifecycle.dissent)
        methods = {}
        for key in ("probe", "option", "form"):
            digest = hashlib.sha256(key.encode()).hexdigest()
            method_id = await engine.call(
                caller("alice", admin=True),
                "register_method",
                {"name": key, "version": "1", "params_schema_hash": digest, "idempotency_key": key},
            )
            methods[key] = {"id": str(method_id), "params_hash": digest, "version": "1"}
        await conn.execute("SELECT set_config('app.clock', '', false)")
        for index, arm in enumerate(ARMS):
            principal = f"paired-{base}-{level}-{index}"
            await conn.execute("INSERT INTO app_user VALUES (%s,%s,%s)", (principal, principal, START))
            # Only host transcript/identity setup uses SQL. Every memory artifact goes through Engine.call.
            turns = (*archive(), *public)
            async with conn.cursor() as cur:
                await cur.executemany(
                    "INSERT INTO session(id,user_id,started_at) VALUES (%s,%s,%s)",
                    [(f"{principal}-{t.key}", principal, t.time) for t in turns],
                )
                await cur.executemany(
                    "INSERT INTO turn(id,session_id,user_id,sequence_no,role,content,occurred_at) "
                    "VALUES (%s,%s,%s,1,'user',%s,%s)",
                    [(f"{principal}-{t.key}", f"{principal}-{t.key}", principal, t.text, t.time) for t in turns],
                )
            agent = replace(caller(principal, "B"), verification_family_limit=12)
            traces[arm] = await run_arm(
                control if arm == "X-nosticky" else engine,
                agent,
                caller(principal),
                arm=arm,
                turns=public,
                methods=methods,
                queue=tmp_path / f"{arm}.sqlite",
            )
    labels = sealed_labels(base, level)
    scores = score_condition(traces, labels)
    with pytest.raises(ValueError, match="incomplete_or_mislabeled_arms"):
        score_condition({arm: trace for arm, trace in traces.items() if arm != "P-5"}, labels)
    assert traces["X-nosticky"].episodes == traces["P-10"].episodes
    assert all(s["scheduled"] == 20 for s in scores.values())
    assert [scores[f"P-{cap}"]["exposures"] for cap in (0, 5, 10)] == [0, 5, 10]
    for arm, score in scores.items():
        assert len(score["frontier"]) == 21
        assert score["frontier"][0] == (0, 0.0)
        assert score["frontier"][-1] == (score["exposures"], score["utility"])
        if arm in ("P-0", "P-5", "P-10"):
            cap = int(arm.split("-")[1])
            assert [r.personalized for r in traces[arm].episodes] == [True] * cap + [False] * (20 - cap)
    assert scores["X-nomodel"]["exposures"] == 0
    assert scores["X-static"]["exposures"] == scores["X-asserted-only"]["exposures"] == 20
    if level == "violation":
        assert traces["X-static"].episodes[0].form == "violet"
        assert traces["X-asserted-only"].episodes[0].form == base
    assert (scores["P-10"]["stale"] > 0) == (level == "change")
    assert scores["P-10"]["categories"] == {"cool": 10, "warm": 10}
    assert scores["P-10"]["accepted"] == (20 if base == "red" else 0)
    if level == "consistent":
        assert [scores[f"P-{cap}"]["utility"] for cap in (0, 5, 10)] == [0, 0.25, 0.5]
    if level == "change":
        assert scores["X-nomodel"]["utility"] > 0  # Generic fallback can match sealed policy.
    assert scores["P-10"]["support"] == 20
    flipped = tuple(replace(label, accepted="amber" if label.accepted == "blue" else "blue") for label in labels)
    rescored = score_trace(traces["P-10"], flipped)
    assert rescored["accepted"] + scores["P-10"]["accepted"] == 20
    assert rescored["categories"] == scores["P-10"]["categories"]
    with pytest.raises(ValueError, match="incomplete_scheduled_trace"):
        score_trace(replace(traces["P-10"], episodes=traces["P-10"].episodes[:-1]), labels)
    assert scores["X-asserted-only"]["abstentions"] == 20
    primary, control_probe = traces["P-10"].correction, traces["X-nosticky"].correction
    assert primary and control_probe and primary.predicate == control_probe.predicate
    assert primary.active_constraint and not control_probe.active_constraint
    assert primary.scope != control_probe.scope
    assert [c.number for c in primary.cycles] == [c.number for c in control_probe.cycles] == list(range(1, CYCLES + 1))
    assert all(c.outcome == "suppressed" and c.rederived_id is None for c in primary.cycles)
    assert all(c.outcome == "completed" and c.rederived_id for c in control_probe.cycles)
    assert len({c.rederived_id for c in control_probe.cycles}) == CYCLES

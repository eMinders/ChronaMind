"""Actual own_U development stream through production public calls and a separate scorer."""

import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

import pytest
from psycopg import AsyncConnection

from chronamind_cognition.facets import infer_facet
from custom_memory_engine.api.entry import CallerContext, Engine
from custom_memory_engine.api.read_handlers import Artifact
from custom_memory_engine.api.runtime import DbTargets, Receipt, Rejected
from custom_memory_engine.api.wiring import wire_engine
from custom_memory_engine.engine.provenance import ProvenanceView
from custom_memory_engine.grounding.sources import canonical_hash
from custom_memory_engine.scope.provenance import VisibleReference
from evaluation.user_model.metrics import PreferenceSnapshot
from evaluation.user_model.public_replay_scores import score_public_replay
from research.benchmarks.own_U.generator import UserEvent, generate_suite_u
from tests.integration.test_api_wiring_structure import HASH, T0, caller, database, world  # noqa: F401
from tests.integration.test_infer_db import method

pytestmark = pytest.mark.integration
REPORT_PATH = Path(__file__).resolve().parents[2] / "tests/fixtures/user_model_dev_baseline.json"


async def observe(conn: AsyncConnection, engine: Engine, user: CallerContext, event: UserEvent) -> str:
    """Seed the transcript exactly as delivered, then ingest its grounded episode through the public API."""
    await conn.execute(
        "INSERT INTO session (id,user_id,started_at) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
        (event.session_id, user.principal, event.occurred_at),
    )
    await conn.execute(
        "INSERT INTO turn (id,session_id,user_id,sequence_no,role,content,occurred_at) "
        "VALUES (%s,%s,%s,%s,'user',%s,%s)",
        (event.event_id, event.session_id, user.principal, event.turn_index + 1, event.content, event.occurred_at),
    )
    result = await engine.call(
        user,
        "ingest_episode",
        dict(
            scope=user.write_scope,
            source=dict(
                type="turn", ref=event.event_id, span=event.content, content_hash=canonical_hash(event.content)
            ),
            content=event.content,
            event_time=event.occurred_at.isoformat(),
            idempotency_key=event.event_id,
        ),
    )
    assert isinstance(result, Receipt)
    return result.id


async def replay(
    conn: AsyncConnection,
    engine: Engine,
    user: CallerContext,
    agent: CallerContext,
    events: tuple[UserEvent, ...],
    ref: dict[str, str],
    correction_method: dict[str, str],
) -> tuple[list[PreferenceSnapshot], list[str | None], dict]:
    # No future events or evaluator labels are passed to infer_facet.
    sources: dict[str, list[str]] = defaultdict(list)
    current: dict[str, str] = {}
    snapshots = []
    actions = []
    effects = 0
    corrected_value = None
    blocked = recovered = 0

    async def infer(slot: str, method_ref: dict[str, str], key_override: str | None = None) -> object:
        return await infer_facet(
            engine,
            agent,
            scope=agent.write_scope,
            slot=slot,
            source_ids=sources[slot],
            method=method_ref,
            idempotency_key=key_override,
        )

    for event in events:
        slot = event.context
        key = "pref_" + slot.removeprefix("context_")
        actions.append(current.get(key))
        sources[slot].append(await observe(conn, engine, user, event))

        receipt = await infer(slot, ref)
        if receipt is None:
            current.pop(key, None)
        else:
            assert isinstance(receipt, Receipt)
            args = {"artifact_id": receipt.id}
            item = await engine.call(agent, "get", args)
            assert isinstance(item, Artifact) and item.channel == "hypotheses" and item.um_facet == "preference"
            assert item.allowed_uses == ("form",) and item.semantic_slot
            current[key] = item.semantic_slot.rsplit(".", 1)[-1]
            provenance = await engine.call(agent, "provenance", {**args, "depth": 2})
            assert isinstance(provenance, ProvenanceView)
            grounded = {
                edge.reference.source_id for edge in provenance.edges if isinstance(edge.reference, VisibleReference)
            }
            assert len(grounded.intersection(sources[slot])) >= 2
            effects += 1
        snapshots.append(PreferenceSnapshot(time_point=event.turn_index, preferences=dict(current)))
        # Paired correction probe with its own method family. Keep this intervention
        # out of the uncorrected utility trace. Use a new key to exercise dissent.
        if slot == "context_0" and event.turn_index >= 9:
            probe = await infer(slot, correction_method)
            if event.turn_index == 9:
                assert isinstance(probe, Receipt)
                await engine.call(user, "dissent", {"artifact_id": probe.id, "note": "changed_choice"})
                corrected_value = current[key]
                retry = await infer(slot, correction_method, "probe-after-dissent")
                assert isinstance(retry, Rejected) and retry.reason_code == "negative_constraint_active"
                blocked += 1
            elif isinstance(probe, Rejected):
                assert probe.reason_code == "negative_constraint_active" and current[key] == corrected_value
                blocked += 1
            elif isinstance(probe, Receipt):
                assert current[key] != corrected_value
                recovered += 1
    return snapshots, actions, dict(receipts=effects, blocked=blocked, recovered=recovered)


async def test_public_development_scenarios_score_the_real_inference_trace_in_each_noise_regime(database) -> None:  # noqa: F811
    suite = generate_suite_u("dev")
    public = suite.public_scenarios()
    regimes = {s.scenario_id: s.noise_level for s in suite.scenarios}
    results = defaultdict(list)
    async with world(database) as (conn, initial, _schema):
        assert isinstance(initial.resolver, DbTargets)
        engine = wire_engine(initial.resolver.runtime)
        ref = await method(engine)
        correction_id = await engine.call(
            caller("alice", admin=True),
            "register_method",
            dict(name="correction-probe", version="1", params_schema_hash=HASH, idempotency_key="probe-method"),
        )
        assert isinstance(correction_id, str)
        correction_method = {**ref, "id": correction_id}
        await conn.execute("SELECT set_config('app.clock', '', false)")
        for scenario_id, events in public:
            assert scenario_id.startswith("own_U_dev_") and len(events) == 24
            user = scenario_id.lower()
            await conn.execute("INSERT INTO app_user VALUES (%s,%s,%s)", (user, "ext-" + user, T0))
            snapshots, actions, counts = await replay(
                conn, engine, caller(user), caller(user, "B"), events, ref, correction_method
            )
            scored = score_public_replay(events, snapshots, actions)
            assert scored["correct_revision"][0] is not None and counts["blocked"] and counts["recovered"]
            results[regimes[scenario_id]].append({**scored, **counts})
    assert {k: len(v) for k, v in results.items()} == {"consistent": 7, "inconsistent": 7, "evolving": 6}
    expected = json.loads(REPORT_PATH.read_text())
    for level, users in results.items():
        summary = {k: mean(u[k] for u in users) for k in ("UM1", "precision", "recall", "UM2", "UM4")}
        summary.update(
            {k: sum(u[k] for u in users) for k in ("stale", "interventions", "receipts", "blocked", "recovered")}
        )
        summary["correct_revision"] = mean(u["correct_revision"][0] for u in users)
        summary["UM3"] = {d: mean(u["UM3"][d] for u in users) for d in (1, 5)}
        assert all(u["UM3"][20] is None and u["UM9"] is None for u in users)
        summary["UM10"] = [
            (round(mean(u["UM10"][t][0] for u in users), 5), round(mean(u["UM10"][t][1] for u in users), 5))
            for t in range(25)
        ]
        assert json.loads(json.dumps(summary)) == expected[level]

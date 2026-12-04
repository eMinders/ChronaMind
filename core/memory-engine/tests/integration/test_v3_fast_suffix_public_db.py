"""Observe both frozen policies through the public PostgreSQL engine on invented histories."""

import asyncio
import json
from collections import Counter
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path

import pytest

from chronamind_cognition.facets import infer_facet
from chronamind_cognition.personalization import personalization_context
from custom_memory_engine.api.entry import CallerContext
from custom_memory_engine.api.facet_predicate import Observation, read_observation
from custom_memory_engine.api.read_handlers import Artifact
from custom_memory_engine.api.runtime import Receipt, Rejected
from evaluation.pilot.w5_public_personalization import Turn, ingest
from research.behavioral.v3_fast_suffix_comparison import CASES, COLORS, POLICIES, SLOT, proposal
from tests.integration.test_api_wiring_lifecycle_db import caller, database, world  # noqa: F401
from tests.integration.test_api_wiring_structure import T0

pytestmark = pytest.mark.integration
PREDICTIONS = Path(__file__).resolve().parents[2] / "research/behavioral/predictions.json"


async def test_complete_behavioral_suffix_comparison_on_public_postgresql(database) -> None:  # noqa: F811
    calls: Counter[str] = Counter()
    predictions = {}
    async with world(database) as (conn, engine, _schema):

        class Meter:
            async def call(self, ctx: CallerContext, operation: str, arguments: Mapping[str, object]) -> object:
                calls[operation] += 1
                assert calls.total() <= 1200
                return await engine.call(ctx, operation, arguments)

        public = Meter()
        digest = "a" * 64
        method_id = await public.call(
            caller("alice", admin=True),
            "register_method",
            {
                "name": "behavioral",
                "version": "1",
                "params_schema_hash": digest,
                "idempotency_key": "behavioral",
            },
        )
        method = {"id": str(method_id), "version": "1", "params_hash": digest}
        await conn.execute("SELECT set_config('app.clock', '', false)")
        rejections: Counter[str] = Counter()
        for arm, policy in enumerate(POLICIES):
            predictions[policy] = {}
            for index, case in enumerate(CASES):
                principal = f"behavioral-{index}-{arm}"
                await conn.execute("INSERT INTO app_user VALUES (%s,%s,%s)", (principal, principal, T0))
                user, agent = caller(principal), caller(principal, "B")
                history: list[Observation | None] = []
                values = []
                for i, symbol in enumerate(case.seen):
                    text = (
                        f"For context_2, I went with action_2_{COLORS[symbol]}."
                        if symbol in COLORS
                        else "No choice today."
                    )
                    key = f"t{i}"
                    ref = f"{principal}-{key}"
                    when = T0 - timedelta(days=8 - i)
                    await conn.execute(
                        "INSERT INTO session(id,user_id,started_at) VALUES (%s,%s,%s)", (ref, principal, when)
                    )
                    await conn.execute(
                        "INSERT INTO turn(id,session_id,user_id,sequence_no,role,content,occurred_at) "
                        "VALUES (%s,%s,%s,1,'user',%s,%s)",
                        (ref, ref, principal, text, when),
                    )
                    aid = await ingest(public, user, Turn(key, when, text))
                    evidence = await public.call(agent, "get", {"artifact_id": aid})
                    assert isinstance(evidence, Artifact) and evidence.content == text
                    history.append(read_observation(aid, user.write_scope, evidence.content))
                    proposed = proposal(policy, history, user.write_scope)
                    value = None
                    if proposed:
                        receipt = await infer_facet(
                            public,
                            agent,
                            scope=user.write_scope,
                            slot=SLOT,
                            source_ids=proposed.sources,
                            method=method,
                        )
                        if isinstance(receipt, Rejected):
                            rejections[f"{policy}/{receipt.reason_code}"] += 1
                        else:
                            assert isinstance(receipt, Receipt) and receipt.effect == "inferred"
                            visible = await personalization_context(public, agent, scope=user.write_scope, use="form")
                            if any(
                                r.artifact_id == receipt.id and r.semantic_slot == proposed.predicate.key
                                for r in visible
                            ):
                                value = proposed.predicate.value
                    values.append(value)
                predictions[policy][case.name] = values
    record = dict(predictions=predictions, public_calls=dict(calls), rejections=dict(rejections))
    assert record == json.loads(await asyncio.to_thread(PREDICTIONS.read_text))
    assert all(len(row) == 7 for cases in predictions.values() for row in cases.values())

"""Synthetic paired correction replay and retry under the deployed public API role."""

import hashlib

import pytest

from chronamind_cognition.reflection import ReflectionTarget, reflect
from custom_memory_engine.api.lifecycle_handlers import ConstraintList
from custom_memory_engine.api.runtime import Receipt
from custom_memory_engine.grounding.sources import canonical_hash
from evaluation.user_model.dissent_development import CYCLES, JOBS, replay
from tests.integration.test_api_wiring_lifecycle_db import world
from tests.integration.test_api_wiring_structure import T0, caller, database  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("mode", ["sticky", "nosticky"])
async def test_the_seven_cycle_pair_replays_identical_public_opportunities(database, mode) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _):
        agent, user = caller("alice", "B"), caller("alice")
        await conn.execute("SELECT set_config('app.clock', '', false)")
        methods = {}
        for family, _ in JOBS:
            digest = hashlib.sha256(family.encode()).hexdigest()
            identifier = await engine.call(
                caller("alice", admin=True),
                "register_method",
                dict(name=family, version="1", params_schema_hash=digest, idempotency_key=family),
            )
            methods[family] = dict(id=str(identifier), version="1", params_hash=digest)
        texts, ids = [], []
        for i in range(2 * (CYCLES + 1)):
            context, color = i % 2, ("blue", "green")[i % 2]
            text = f"For context_{context}, I went with action_{context}_{color}."
            ref = f"event-{i}"
            await conn.execute(
                "INSERT INTO turn (id,session_id,user_id,sequence_no,role,content,occurred_at) "
                "VALUES (%s,'s-alice','alice',%s,'user',%s,%s)",
                (ref, i + 2, text, T0),
            )
            receipt = await engine.call(
                agent,
                "ingest_episode",
                dict(
                    scope=agent.write_scope,
                    content=text,
                    source=dict(type="turn", ref=ref, span=text, content_hash=canonical_hash(text)),
                    event_time=T0.isoformat(),
                    idempotency_key=ref,
                ),
            )
            assert isinstance(receipt, Receipt)
            texts.append(text)
            ids.append(receipt.id)
        result = await replay(engine, agent, user, mode, methods, texts, ids)
        assert result.unrelated == tuple(range(1, 8))
        assert result.rederived == (() if mode == "sticky" else tuple(range(1, 8)))
        assert result.um8 == (0 if mode == "sticky" else 1)
        print(result.manifest)
        if mode == "sticky":
            listing = await engine.call(agent, "constraints", {})
            assert isinstance(listing, ConstraintList) and len(listing.constraints) == 1
            denial = listing.constraints[0]
            target = ReflectionTarget(denial.scope_path, denial.predicate_key, denial.method_family)

            async def interrupted() -> None:
                raise RuntimeError("interrupted_before_proposal")

            assert await reflect(engine, agent, target, interrupted) is None
            await engine.call(user, "lift", dict(constraint_id=denial.constraint_id, evidence_artifact_id=ids[-2]))
            with pytest.raises(RuntimeError, match="interrupted_before_proposal"):
                await reflect(engine, agent, target, interrupted)
            # Deletion reactivation is covered by the engine's dedicated public lifecycle suite. This
            # workflow records the grounded lift and keeps its retry gate content-free.
            lifted = await engine.call(agent, "constraints", {})
            assert isinstance(lifted, ConstraintList) and lifted.constraints == ()

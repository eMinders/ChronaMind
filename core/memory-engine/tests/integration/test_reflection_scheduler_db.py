"""Development replay through the deployment's engine, runtime role, clock and deletion closure."""

import asyncio
from pathlib import Path
from typing import Literal

import pytest

from chronamind_cognition.scheduler import (
    PublicEngine,
    ReflectionLook,
    ReflectionQueue,
    enqueue_reflection,
    run_reflection,
)
from custom_memory_engine.api.entry import CallerContext
from custom_memory_engine.api.runtime import Receipt
from tests.integration.test_api_wiring_lifecycle_db import (
    INHERITED,
    INHERITED_ID,
    PERSONA_HASH,
    caller,
    grounded,
    inferred,
    world,
)
from tests.integration.test_api_wiring_structure import database  # noqa: F401
from tests.test_reflection_scheduler import BLOCKS, LIMITS

pytestmark = pytest.mark.integration


async def test_development_replay_rechecks_deletion_dissent_and_rls_before_reflection(
    database,  # noqa: F811
    tmp_path: Path,
) -> None:
    queue = ReflectionQueue(tmp_path / "queue", LIMITS)
    async with world(database) as (conn, engine, _):
        await grounded(conn, "ground")
        await grounded(conn, "temporary")
        await grounded(conn, "late-delete")
        await inferred(conn, "dissented")
        alice = caller("alice", "B")
        bob = caller("bob", "B")

        async def enqueue(ctx: CallerContext, n: int) -> str:
            return await enqueue_reflection(
                queue,
                engine,
                ctx,
                artifact_id="ground",
                method_family=INHERITED,
                predicate_key="statement",
                trigger="explicit",
                blocks=BLOCKS[:n],
                now=0,
            )

        effects: list[str] = []

        async def dispatch(public: PublicEngine, ctx: CallerContext, look: ReflectionLook) -> Literal["completed"]:
            await public.call(ctx, "get", {"artifact_id": look.target.artifact_id})
            effects.append(look.idempotency_key)
            return "completed"

        async def run() -> str:
            return await run_reflection(queue, engine, alice, clock=lambda: 0, dispatch=dispatch)

        assert await enqueue(bob, 1) == "suppressed"
        assert await enqueue(alice, 1) == "queued"
        assert await run() == "completed"
        assert await enqueue(alice, 1) == "duplicate"
        assert await run() == "idle"
        assert await enqueue(alice, 2) == "queued"
        await engine.call(caller("alice", "C"), "delete", {"scope": "memory", "target_ref": "temporary"})
        assert await run() == "obsolete"
        assert await enqueue(alice, 3) == "queued"
        await engine.call(caller("alice", "C"), "dissent", {"artifact_id": "dissented", "note": "user_dissent"})
        assert await run() == "suppressed"
        assert len(effects) == 1

        # Simulate a deletion during expensive processing, after worker preflight.
        assert (
            await enqueue_reflection(
                queue,
                engine,
                alice,
                artifact_id="ground",
                method_family="another-family",
                predicate_key="statement",
                trigger="explicit",
                blocks=BLOCKS[:1],
                now=0,
            )
            == "queued"
        )

        async def delete_during_dispatch(
            public: PublicEngine, ctx: CallerContext, look: ReflectionLook
        ) -> Literal["completed"]:
            await engine.call(caller("alice", "C"), "delete", {"scope": "memory", "target_ref": "late-delete"})
            await public.call(
                ctx,
                "infer",
                {
                    "scope": ctx.write_scope,
                    "idempotency_key": look.idempotency_key,
                    "sources": ["ground"],
                    "statement": "I moved to Berlin",
                    "method": {"id": INHERITED_ID, "version": "1", "params_hash": PERSONA_HASH},
                },
            )
            pytest.fail("obsolete inference escaped worker preflight")

        assert (
            await run_reflection(queue, engine, alice, clock=lambda: 0, dispatch=delete_during_dispatch)
            == "suppressed"
        )


async def test_retry_after_a_committed_inference_replays_the_same_engine_receipt(
    database,  # noqa: F811
    tmp_path: Path,
) -> None:
    path = tmp_path / "queue"
    queue = ReflectionQueue(path, LIMITS)
    async with world(database) as (conn, engine, _):
        await grounded(conn, "source", content="I prefer morning meetings")
        alice = caller("alice", "B")
        assert (
            await enqueue_reflection(
                queue,
                engine,
                alice,
                artifact_id="source",
                method_family=INHERITED,
                predicate_key="statement",
                trigger="explicit",
                blocks=BLOCKS[:1],
                now=0,
            )
            == "queued"
        )
        effects: list[str] = []

        async def dispatch(public: PublicEngine, ctx: CallerContext, look: ReflectionLook) -> Literal["completed"]:
            receipt = await public.call(
                ctx,
                "infer",
                {
                    "scope": ctx.write_scope,
                    "method": {"id": INHERITED_ID, "version": "1", "params_hash": PERSONA_HASH},
                    "sources": [look.target.artifact_id],
                    "statement": "I prefer morning meetings",
                    "idempotency_key": look.idempotency_key,
                },
            )
            assert isinstance(receipt, Receipt)
            effects.append(receipt.id)
            if len(effects) == 1:
                raise asyncio.CancelledError
            return "completed"

        with pytest.raises(asyncio.CancelledError):
            await run_reflection(queue, engine, alice, clock=lambda: 0, dispatch=dispatch)
        restarted = ReflectionQueue(path, LIMITS)
        assert await run_reflection(restarted, engine, alice, clock=lambda: 10, dispatch=dispatch) == "completed"
        assert len(effects) == 2 and effects[0] == effects[1]

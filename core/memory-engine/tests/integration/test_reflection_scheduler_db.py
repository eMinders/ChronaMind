"""Development replay through the deployment's engine, runtime role, clock, deletion closure, and PostgreSQL queue."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Literal
from uuid import uuid4

import pytest
from psycopg import AsyncConnection, sql
from psycopg.conninfo import make_conninfo
from psycopg.errors import InsufficientPrivilege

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
from tests.test_reflection_scheduler import ALICE, BLOCKS, BOB, LIMITS, TARGET

pytestmark = pytest.mark.integration


def _dsn(database) -> str:  # noqa: F811
    config, _ = database
    return config.database_url.get_secret_value()


async def test_development_replay_rechecks_deletion_dissent_and_rls_before_reflection(
    database,  # noqa: F811
) -> None:
    queue = ReflectionQueue(_dsn(database), LIMITS, queue_name="replay-" + uuid4().hex[:8])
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
) -> None:
    dsn = _dsn(database)
    queue_name = "retry-" + uuid4().hex[:8]
    queue = ReflectionQueue(dsn, LIMITS, queue_name=queue_name)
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
        restarted = ReflectionQueue(dsn, LIMITS, queue_name=queue_name)
        assert await run_reflection(restarted, engine, alice, clock=lambda: 10, dispatch=dispatch) == "completed"
        assert len(effects) == 2 and effects[0] == effects[1]


async def test_postgres_reflection_queue_supports_multi_replica_claims_leases_and_isolation(
    database,  # noqa: F811
) -> None:
    """``V2-D07``, ``V2-D144``: multi-replica ``SKIP LOCKED`` claims, lease expiry, config lock, and isolation."""
    config, engine_schema = database
    dsn = config.database_url.get_secret_value()

    # V2-D07 structural guard: ReflectionQueue must refuse to co-locate inside the memory engine schema.
    with pytest.raises(ValueError, match="cognition_schema_must_be_isolated_from_engine"):
        ReflectionQueue(dsn, LIMITS, schema_name=engine_schema)

    cognition_schema = "cme_cognition_" + uuid4().hex[:8]
    queue_name = "multi-" + uuid4().hex[:8]
    with ReflectionQueue(dsn, LIMITS, schema_name=cognition_schema, queue_name=queue_name) as replica_a:
        assert replica_a.enqueue(ALICE, TARGET, "explicit", BLOCKS[:1], now=0) == "queued"

        # Four independent replicas racing on PostgreSQL: FOR UPDATE SKIP LOCKED yields strictly one winner.
        def claim_from_fresh_replica(_: int) -> ReflectionLook | None:
            replica = ReflectionQueue(dsn, LIMITS, schema_name=cognition_schema, queue_name=queue_name)
            return replica.claim(ALICE, now=0)

        with ThreadPoolExecutor(max_workers=4) as pool:
            leases = list(pool.map(claim_from_fresh_replica, range(4)))
        winners = [lease for lease in leases if lease is not None]
        assert len(winners) == 1
        first = winners[0]
        assert replica_a.claim(BOB, now=10) is None
        assert replica_a.claim(ALICE, now=9) is None

        # Lease expiry across restarts preserves attempt budget and fences stale completions.
        replica_b = ReflectionQueue(dsn, LIMITS, schema_name=cognition_schema, queue_name=queue_name)
        second = replica_b.claim(ALICE, now=10)
        assert second is not None and second == replace(first, attempt=2)
        assert replica_a.finish(ALICE, first, "completed", now=10) == "lease_lost"
        assert replica_b.finish(ALICE, second, "retry", now=11) == "ready"
        assert replica_b.claim(ALICE, now=14) is None
        third = replica_b.claim(ALICE, now=15)
        assert third is not None and third == replace(first, attempt=3)
        assert replica_b.claim(ALICE, now=25) is None
        assert replica_b.finish(ALICE, third, "completed", now=25) == "lease_lost"

        # Changing limits on an existing queue is refused.
        with pytest.raises(ValueError, match="scheduler_configuration_changed"):
            ReflectionQueue(dsn, replace(LIMITS, jobs=99), schema_name=cognition_schema, queue_name=queue_name)

        # Tier B isolation control: a role with USAGE+DML ONLY on `cme_cognition_*` (zero CREATE, zero engine grants)
        # can operate ReflectionQueue and WatchJournal while remaining completely barred from engine tables.
        replica_a.watch_journal()
        cog_role = "cme_cog_" + uuid4().hex[:10]
        cog_pass = uuid4().hex
        async with await AsyncConnection.connect(dsn, autocommit=True) as admin:
            await admin.execute(
                sql.SQL("CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS PASSWORD {}").format(
                    sql.Identifier(cog_role), sql.Literal(cog_pass)
                )
            )
            await admin.execute(
                sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                    sql.Identifier(cognition_schema), sql.Identifier(cog_role)
                )
            )
            await admin.execute(
                sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}").format(
                    sql.Identifier(cognition_schema), sql.Identifier(cog_role)
                )
            )
            await admin.execute(
                sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {} TO {}").format(
                    sql.Identifier(cognition_schema), sql.Identifier(cog_role)
                )
            )
        try:
            cog_dsn = make_conninfo(dsn, user=cog_role, password=cog_pass)
            isolated_queue = ReflectionQueue(cog_dsn, LIMITS, schema_name=cognition_schema, queue_name="isolated")
            assert isolated_queue.enqueue(ALICE, TARGET, "explicit", BLOCKS[:1], now=0) == "queued"
            claimed = isolated_queue.claim(ALICE, now=0)
            assert claimed is not None
            assert isolated_queue.finish(ALICE, claimed, "completed", now=1) == "completed"
            async with await AsyncConnection.connect(cog_dsn, autocommit=True) as cog_conn:
                with pytest.raises(InsufficientPrivilege):
                    await cog_conn.execute(
                        sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(engine_schema, "memory_version"))
                    )
        finally:
            async with await AsyncConnection.connect(dsn, autocommit=True) as admin:
                await admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(cog_role)))
                await admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(cog_role)))

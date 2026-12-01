"""Synthetic transaction-order controls for the optional in-process cognition write fence."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from psycopg import AsyncConnection

from custom_memory_engine.api.entry import EntryError
from custom_memory_engine.api.runtime import Receipt, Runtime
from custom_memory_engine.api.wiring import wire_engine
from tests.integration.test_api_wiring_lifecycle_db import (
    INHERITED_ID,
    PERSONA_HASH,
    caller,
    grounded,
    inferred,
    record,
    world,
)
from tests.integration.test_api_wiring_structure import connect, database  # noqa: F401

pytestmark = pytest.mark.integration


async def test_public_reads_do_not_acquire_the_prepared_write_lock(database) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _), connect(database) as holder:
        await grounded(conn, "source")
        ctx = replace(caller("alice", "B"), expected_deletion_epoch=99)
        async with holder.transaction():
            await holder.execute("SELECT pg_advisory_xact_lock(hashtext('alice'))")
            async with asyncio.timeout(5):
                for operation in ("get", "stats"):
                    await engine.call(ctx, operation, {"artifact_id": "source"})
                await engine.call(ctx, "constraints", {"include_lifted": False})


@pytest.mark.parametrize("operation", ["infer", "verify", "refute"])
async def test_a_fixed_transaction_snapshot_cannot_validate_a_prepared_write(database, operation: str) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _):
        await inferred(conn, "belief")
        await conn.execute("SET default_transaction_isolation = 'repeatable read'")
        ctx = replace(caller("alice", "B"), expected_deletion_epoch=0)
        with pytest.raises(EntryError) as exc:
            await engine.call(ctx, operation, arguments(operation))
        assert exc.value.detail == "epoch_fence_read_committed_required"


def arguments(operation: str) -> dict[str, object]:
    if operation == "infer":
        return {
            "scope": "/u/alice/",
            "method": {"id": INHERITED_ID, "version": "1", "params_hash": PERSONA_HASH},
            "sources": ["src-belief"],
            "statement": "support for belief",
            "idempotency_key": "scheduled",
        }
    if operation == "verify":
        return {"artifact_id": "belief", "verification": record("belief", outcome="refuted")}
    return {
        "artifact_id": "belief",
        "reason": "counter_evidence",
        "counter_evidence": [{"type": "turn", "ref": "src-belief"}],
    }


@pytest.mark.parametrize("operation", ["infer", "verify", "refute"])
@pytest.mark.parametrize("deletion_first", [True, False])
async def test_deletion_and_prepared_write_serialize_in_both_commit_orders(
    database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    deletion_first: bool,
) -> None:
    async with world(database) as (first_conn, first_engine, schema), connect(database) as second_conn:
        await inferred(first_conn, "belief")
        await grounded(first_conn, "unrelated")
        role = first_engine.resolver.runtime.role  # type: ignore[attr-defined]
        second_engine = wire_engine(Runtime(second_conn, role, schema))
        alice = caller("alice", "B")
        prepared = replace(alice, expected_deletion_epoch=0)
        delete = (caller("alice", "C"), "delete", {"scope": "memory", "target_ref": "unrelated"})
        effect = (prepared, operation, arguments(operation))
        first, second = (delete, effect) if deletion_first else (effect, delete)
        locked, release = asyncio.Event(), asyncio.Event()
        real_session = Runtime.session

        @asynccontextmanager
        async def paused_commit(runtime: Runtime, principal: str) -> AsyncIterator[AsyncConnection]:
            async with real_session(runtime, principal) as conn:
                yield conn
                if conn is first_conn and not locked.is_set():
                    cursor = await conn.execute(
                        "SELECT EXISTS (SELECT FROM pg_locks WHERE pid=pg_backend_pid() "
                        "AND locktype='advisory' AND granted AND objid=(hashtext('alice')::bigint & 4294967295))"
                    )
                    if (await cursor.fetchone())[0]:  # type: ignore[index]
                        locked.set()
                        await release.wait()

        monkeypatch.setattr(Runtime, "session", paused_commit)
        tasks = [asyncio.create_task(first_engine.call(*first))]
        try:
            async with asyncio.timeout(8):
                await locked.wait()
                tasks.append(asyncio.create_task(second_engine.call(*second)))
                # The holder observes its rival waiting on *its own* exact advisory lock. No timing assumption.
                while True:
                    cursor = await first_conn.execute(
                        "SELECT EXISTS (SELECT FROM pg_locks WHERE pid=%s "
                        "AND locktype='advisory' AND NOT granted AND objid=(hashtext('alice')::bigint & 4294967295) "
                        "AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))",
                        (second_conn.info.backend_pid,),
                    )
                    if (await cursor.fetchone())[0]:  # type: ignore[index]
                        break
                    assert not tasks[1].done(), "competing transaction passed the fence"
                    await asyncio.sleep(0)
        finally:
            release.set()
            outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        assert not isinstance(outcomes[0], BaseException), outcomes[0]
        if deletion_first:
            error = outcomes[1]
            assert isinstance(error, EntryError)
            assert (error.code, error.detail) == (
                "rejected" if operation == "infer" else "precondition_failed",
                "stale_deletion_epoch",
            )
            # The exact same arguments still work for legacy callers with no epoch, after the deletion committed.
            assert isinstance(await second_engine.call(alice, operation, arguments(operation)), Receipt)
        else:
            assert isinstance(outcomes[0], Receipt)
            assert not isinstance(outcomes[1], BaseException), outcomes[1]

"""Asynchronous embedding backfill used during a model or dimension cutover (V2-D142)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import cast

from psycopg import AsyncConnection, sql
from psycopg.rows import tuple_row
from pydantic import JsonValue

from custom_memory_engine.deletion.closure import (
    current_deletion_epoch,
    guard_verification_commit,
    require_current_deletion_epoch,
)
from custom_memory_engine.engine.ingest import attach_embedding
from custom_memory_engine.queue.contracts import NewJob
from custom_memory_engine.security.scoping import tenant_scope
from custom_memory_engine.semantic.contracts import Embedder

JOB_KIND = "embedding_backfill"


def job_for(*, user_id: str, target_model: str, job_id: str, idempotency_key: str) -> NewJob:
    """Build an idempotent queue entry for one tenant's target model."""
    if not target_model.strip():
        raise ValueError("embedding_backfill_model_required")
    return NewJob(
        id=job_id,
        user_id=user_id,
        kind=JOB_KIND,
        idempotency_key=idempotency_key,
        payload=cast(JsonValue, {"target_model": target_model}),
    )


async def load_backfill_page(
    connection: AsyncConnection,
    *,
    user_id: str,
    target_model: str,
    schema_name: str,
    role: str,
    after_id: str | None,
    limit: int,
    epoch: int,
) -> tuple[tuple[str, str], ...]:
    """Read one bounded, authorized keyset page that has no vector for ``target_model``."""
    async with tenant_scope(connection, user_id, role=role):
        await require_current_deletion_epoch(connection, user_id, epoch, schema_name=schema_name)
        async with connection.cursor(row_factory=tuple_row) as cursor:
            await cursor.execute(
                sql.SQL(
                    "SELECT v.id, v.content FROM {v} AS v "
                    "WHERE v.user_id = %s AND v.status = 'active' AND NOT EXISTS ("
                    "SELECT 1 FROM {e} AS e WHERE e.version_id = v.id AND e.user_id = v.user_id "
                    "AND e.embedding_model = %s) "
                    "AND (%s::text IS NULL OR v.id > %s) ORDER BY v.id LIMIT %s"
                ).format(
                    v=sql.Identifier(schema_name, "memory_version"),
                    e=sql.Identifier(schema_name, "memory_embedding"),
                ),
                (user_id, target_model, after_id, after_id, limit),
            )
            return tuple((str(row[0]), str(row[1])) for row in await cursor.fetchall())


async def backfill(
    connection: AsyncConnection,
    *,
    user_id: str,
    target_model: str,
    embedder: Embedder,
    schema_name: str,
    role: str,
    batch_size: int = 64,
    renew_lease: Callable[[], Awaitable[bool]] | None = None,
) -> int:
    """Embed and persist all missing target vectors, with model calls outside the write transaction."""
    if target_model.strip() != embedder.model:
        raise ValueError("embedding_backfill_model_mismatch")
    async with tenant_scope(connection, user_id, role=role):
        epoch = await current_deletion_epoch(connection, user_id, schema_name=schema_name)
    total = 0
    after_id: str | None = None
    while True:
        if renew_lease is not None and not await renew_lease():
            return total
        batch = await load_backfill_page(
            connection,
            user_id=user_id,
            target_model=target_model,
            schema_name=schema_name,
            role=role,
            after_id=after_id,
            limit=batch_size,
            epoch=epoch,
        )
        if not batch:
            break
        page_after_id = batch[-1][0]
        active_ids = await load_active_ids(
            connection,
            user_id=user_id,
            version_ids=tuple(version_id for version_id, _ in batch),
            schema_name=schema_name,
            role=role,
            epoch=epoch,
        )
        batch = tuple(row for row in batch if row[0] in active_ids)
        if not batch:
            after_id = page_after_id
            continue
        vectors = await embedder.embed([content for _, content in batch])
        if len(vectors) != len(batch):
            raise ValueError("embedding_backfill_cardinality_mismatch")
        async with tenant_scope(connection, user_id, role=role):
            await guard_verification_commit(connection, user_id, epoch, schema_name=schema_name)
            for (version_id, _), vector in zip(batch, vectors, strict=True):
                await attach_embedding(
                    connection,
                    version_id=version_id,
                    user_id=user_id,
                    embedding=vector,
                    embedding_model=target_model,
                    schema_name=schema_name,
                )
                total += 1
        after_id = page_after_id
    return total


async def load_active_ids(
    connection: AsyncConnection,
    *,
    user_id: str,
    version_ids: tuple[str, ...],
    schema_name: str,
    role: str,
    epoch: int,
) -> set[str]:
    """Revalidate page membership immediately before model invocation."""
    async with tenant_scope(connection, user_id, role=role):
        await require_current_deletion_epoch(connection, user_id, epoch, schema_name=schema_name)
        async with connection.cursor(row_factory=tuple_row) as cursor:
            await cursor.execute(
                sql.SQL("SELECT id FROM {v} WHERE user_id = %s AND status = 'active' AND id = ANY(%s)").format(
                    v=sql.Identifier(schema_name, "memory_version")
                ),
                (user_id, list(version_ids)),
            )
            return {str(row[0]) for row in await cursor.fetchall()}


__all__ = ["JOB_KIND", "backfill", "job_for", "load_active_ids", "load_backfill_page"]

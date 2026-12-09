"""RL-093 development-only concurrency and HNSW versus exact recall checks.

This study uses a synthetic compatibility table created inside the disposable test schema. It never loads a
benchmark split, a frozen scenario, or a confirmatory artifact. The synthetic write study uses eight independent
connections inserting disjoint event ranges for one tenant. The mandatory slow-lane test lives in
``test_slow_lane_concurrency_db.py``. The retrieval arm compares the
HNSW vector index with an exact scan over the same synthetic vectors.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import perf_counter

import pytest
from pgvector.psycopg import register_vector_async
from psycopg import AsyncConnection, sql

from custom_memory_engine.config import TestDatabaseConfig as DatabaseConfig
from tests.integration.test_migration_m1 import connect  # noqa: F401
from tests.integration.test_migration_m1 import database as database_fixture  # noqa: F401

pytestmark = pytest.mark.integration
WORKERS = 8
ROWS_PER_WORKER = 500
VECTOR_DIMENSIONS = 384


def vector_literal(values: list[float]) -> str:
    return "[" + ",".join(f"{value:.8f}" for value in values) + "]"


def vector_for(seed: int) -> list[float]:
    values = [math.sin(seed * 0.17 + index * 0.013) for index in range(VECTOR_DIMENSIONS)]
    norm = sum(value * value for value in values) ** 0.5
    return [value / norm for value in values]


@asynccontextmanager
async def concurrency_probe_table(
    database: tuple[DatabaseConfig, str],
) -> AsyncIterator[tuple[DatabaseConfig, str]]:
    config, schema = database
    async with connect(database) as conn:
        await conn.execute(
            sql.SQL(
                "CREATE TABLE {} ("
                "id bigint PRIMARY KEY, tenant text NOT NULL, subject_key text NOT NULL, "
                "predicate_key text NOT NULL, valid_range tstzrange NOT NULL, "
                "recorded_range tstzrange NOT NULL, embedding vector(384) NOT NULL)"
            ).format(sql.Identifier(schema, "concurrency_probe"))
        )
        await conn.execute(
            sql.SQL(
                "ALTER TABLE {} ADD CONSTRAINT concurrency_probe_no_overlap "
                "EXCLUDE USING gist (tenant WITH =, subject_key WITH =, predicate_key WITH =, "
                "valid_range WITH &&, recorded_range WITH &&)"
            ).format(sql.Identifier(schema, "concurrency_probe"))
        )
        await conn.execute(
            sql.SQL("CREATE INDEX concurrency_probe_hnsw ON {} USING hnsw (embedding vector_cosine_ops)").format(
                sql.Identifier(schema, "concurrency_probe")
            )
        )
        yield config, schema
        await conn.execute(sql.SQL("DROP TABLE {} CASCADE").format(sql.Identifier(schema, "concurrency_probe")))


async def insert_worker(config: DatabaseConfig, schema: str, worker: int) -> float:
    started = perf_counter()
    async with await AsyncConnection.connect(
        config.database_url.get_secret_value(), autocommit=False, connect_timeout=5
    ) as conn:
        await register_vector_async(conn)
        await conn.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema)))
        await conn.execute("SET timezone = 'UTC'")
        async with conn.transaction():
            for offset in range(ROWS_PER_WORKER):
                row_id = worker * ROWS_PER_WORKER + offset
                await conn.execute(
                    sql.SQL(
                        "INSERT INTO {} VALUES (%s, 'alice', 'subject', 'predicate', "
                        "tstzrange('2026-01-01'::timestamptz + (%s * interval '1 second'), "
                        "'2026-01-01'::timestamptz + ((%s + 1) * interval '1 second'), '[)'), "
                        "tstzrange(clock_timestamp(), NULL, '[)'), %s::vector)"
                    ).format(sql.Identifier(schema, "concurrency_probe")),
                    (row_id, row_id, row_id, vector_literal(vector_for(row_id))),
                )
    return (perf_counter() - started) * 1000.0


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))
    return ordered[index]


async def test_eight_workers_complete_bitemporal_writes_without_duplicates_or_deadlocks(database_fixture) -> None:  # noqa: F811
    async with concurrency_probe_table(database_fixture) as (config, schema):
        inserted = await asyncio.gather(*(insert_worker(config, schema, worker) for worker in range(WORKERS)))
        async with connect(database_fixture) as conn:
            cursor = await conn.execute(
                sql.SQL("SELECT count(*), count(DISTINCT id) FROM {}").format(
                    sql.Identifier(schema, "concurrency_probe")
                )
            )
            counts = await cursor.fetchone()
        assert counts == (WORKERS * ROWS_PER_WORKER, WORKERS * ROWS_PER_WORKER)
        assert len(inserted) == WORKERS
        assert all(latency >= 0.0 for latency in inserted)
        p50 = percentile(inserted, 0.50)
        p95 = percentile(inserted, 0.95)
        assert p50 > 0.0 and p95 > 0.0
        print(f"worker_timings_ms p50={p50:.3f} p95={p95:.3f}")


async def test_hnsw_recall_is_compared_with_exact_scan(database_fixture) -> None:  # noqa: F811
    async with concurrency_probe_table(database_fixture) as (config, schema):
        await asyncio.gather(*(insert_worker(config, schema, worker) for worker in range(WORKERS)))
        async with connect(database_fixture) as conn:
            queries = [vector_for(index) for index in (1, 17, 101, 255, 511, 777, 1201, 1801)]
            recalls: list[float] = []
            for query in queries:
                async with conn.transaction():
                    await conn.execute("SET LOCAL enable_indexscan = off")
                    await conn.execute("SET LOCAL enable_bitmapscan = off")
                    exact = await conn.execute(
                        sql.SQL("SELECT id FROM {} ORDER BY embedding <=> %s::vector LIMIT 10").format(
                            sql.Identifier(schema, "concurrency_probe")
                        ),
                        (vector_literal(query),),
                    )
                    exact_ids = {row[0] for row in await exact.fetchall()}
                async with conn.transaction():
                    await conn.execute("SET LOCAL enable_seqscan = off")
                    await conn.execute("SET LOCAL hnsw.ef_search = 100")
                    approximate = await conn.execute(
                        sql.SQL("SELECT id FROM {} ORDER BY embedding <=> %s::vector LIMIT 10").format(
                            sql.Identifier(schema, "concurrency_probe")
                        ),
                        (vector_literal(query),),
                    )
                    approximate_ids = {row[0] for row in await approximate.fetchall()}
                recalls.append(len(exact_ids & approximate_ids) / len(exact_ids))
            assert min(recalls) >= 0.90
            async with conn.transaction():
                await conn.execute("SET LOCAL enable_seqscan = off")
                plan = await conn.execute(
                    sql.SQL("EXPLAIN (COSTS OFF) SELECT id FROM {} ORDER BY embedding <=> %s::vector LIMIT 10").format(
                        sql.Identifier(schema, "concurrency_probe")
                    ),
                    (vector_literal(vector_for(1)),),
                )
                plan_lines = [str(row[0]) for row in await plan.fetchall()]
            assert any("concurrency_probe_hnsw" in line for line in plan_lines)
            assert all(0.0 <= recall <= 1.0 for recall in recalls)

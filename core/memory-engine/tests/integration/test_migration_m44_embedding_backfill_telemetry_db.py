"""Verify migration 44 reports embedding backfill jobs without exposing arbitrary kinds."""

from __future__ import annotations

from typing import LiteralString, cast

import pytest

from custom_memory_engine.queue.contracts import NewJob
from custom_memory_engine.queue.telemetry import read_operational_telemetry
from custom_memory_engine.queue.worker import enqueue
from custom_memory_engine.schema.migrate import VERSION, MigrationConfig, MigrationRunner
from tests.integration.rollbacks import rollback_sql
from tests.integration.test_migration_m1 import connect, database  # noqa: F401

pytestmark = pytest.mark.integration


async def test_migration_044_reports_embedding_backfill_and_restores_v43_on_rollback(database) -> None:  # noqa: F811
    config, schema = database
    runner = MigrationRunner(MigrationConfig(database_url=config.database_url, schema_name=schema))

    async with connect(database, user="alice") as conn:
        recorded = await conn.execute("SELECT catalog_sha256 FROM _cme_schema_migrations WHERE version = 43")
        recorded_row = await recorded.fetchone()
        assert recorded_row is not None
        recorded_hash = recorded_row[0]
        await conn.execute(cast(LiteralString, rollback_sql(from_version=VERSION, to_version=43)), prepare=False)
        await conn.commit()
        assert await runner._catalog(conn) == recorded_hash

        await conn.execute(
            "INSERT INTO app_user (id, external_ref, created_at) VALUES ('alice', 'ext-alice', now()) "
            "ON CONFLICT (id) DO NOTHING"
        )
        await enqueue(
            conn,
            NewJob(id="j-embedding-backfill", user_id="alice", kind="embedding_backfill", idempotency_key="m44"),
            schema_name=schema,
        )
        await enqueue(
            conn,
            NewJob(id="j-custom-m44", user_id="alice", kind="custom_m44", idempotency_key="m44-custom"),
            schema_name=schema,
        )
        telemetry = await read_operational_telemetry(conn, schema_name=schema)
        assert telemetry.queue_counts == {("_unknown", "queued"): 2}

        # Applying migration 44 reclassifies existing jobs and keeps unknown kinds private.
        applied = await runner.apply()
        assert (applied.status.state, applied.status.version) == ("applied", VERSION)
        telemetry = await read_operational_telemetry(conn, schema_name=schema)
        assert telemetry.queue_counts == {
            ("embedding_backfill", "queued"): 1,
            ("_unknown", "queued"): 1,
        }

        # Updating and deleting rows also use the expanded allowlist.
        await conn.execute("UPDATE job SET status = 'running' WHERE id = 'j-embedding-backfill'")
        telemetry = await read_operational_telemetry(conn, schema_name=schema)
        assert telemetry.queue_counts == {
            ("embedding_backfill", "running"): 1,
            ("_unknown", "queued"): 1,
        }
        await conn.execute("DELETE FROM job WHERE id = 'j-embedding-backfill'")
        telemetry = await read_operational_telemetry(conn, schema_name=schema)
        assert telemetry.queue_counts == {("_unknown", "queued"): 1}

        await conn.execute(cast(LiteralString, rollback_sql(from_version=VERSION, to_version=43)), prepare=False)
        await conn.commit()
        assert await runner._catalog(conn) == recorded_hash
        status = await runner.status()
        assert (status.state, status.version) == ("pending", 43)
        reapplied = await runner.apply()
        assert (reapplied.status.state, reapplied.status.version) == ("applied", VERSION)

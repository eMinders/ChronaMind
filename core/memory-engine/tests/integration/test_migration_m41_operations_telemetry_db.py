"""Verify migration 41: operational telemetry without BYPASSRLS, triggers, owner safety, and rollback."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import LiteralString, cast
from uuid import uuid4

import pytest
from psycopg import AsyncConnection, sql
from psycopg.errors import InsufficientPrivilege
from pydantic import SecretStr

from custom_memory_engine.deletion.journal import export_to_file
from custom_memory_engine.engine.deletion import delete_memory
from custom_memory_engine.queue.contracts import NewJob
from custom_memory_engine.queue.telemetry import read_operational_telemetry
from custom_memory_engine.queue.worker import enqueue
from custom_memory_engine.schema.migrate import VERSION, MigrationConfig, MigrationRunner
from custom_memory_engine.security import privilege_violations, provision_runtime_role, tenant_scope
from custom_memory_engine.worker.maintenance import MaintenanceSettings, run_maintenance_once
from tests.integration.rollbacks import rollback_sql
from tests.integration.test_migration_m1 import connect, database  # noqa: F401
from tests.integration.test_migration_owner import ordinary_owner

pytestmark = pytest.mark.integration
T0 = datetime(2026, 3, 10, tzinfo=UTC)
DELETION_KEY = b"k" * 32


async def test_migration_041_tracks_queue_journal_and_maintenance_telemetry_and_rolls_back(
    database,  # noqa: F811
    tmp_path: Path,
) -> None:
    config, schema = database
    role = "cme_rt_m41_" + uuid4().hex[:10]
    runner = MigrationRunner(MigrationConfig(database_url=config.database_url, schema_name=schema))

    async with connect(database) as conn:
        await provision_runtime_role(conn, schema, role)
        assert await privilege_violations(conn, schema, role) == []
        await conn.execute(
            "INSERT INTO app_user (id, external_ref, created_at) VALUES ('alice', 'ext-alice', %s)", (T0,)
        )
        await conn.execute("INSERT INTO app_user (id, external_ref, created_at) VALUES ('bob', 'ext-bob', %s)", (T0,))
        await conn.commit()

        # Runtime role can SELECT telemetry tables, but cannot forge or mutate any of them.
        for stmt in (
            "INSERT INTO queue_metrics_aggregate VALUES ('semantic_extraction', 'queued', 99, now())",
            "UPDATE queue_metrics_aggregate SET job_count = 0",
            "DELETE FROM queue_metrics_aggregate",
            "INSERT INTO erasure_journal_status (id, completed_deletions) VALUES (1, 0)",
            "INSERT INTO maintenance_status (id, status) VALUES (1, 'ok')",
        ):
            with pytest.raises(InsufficientPrivilege):
                async with tenant_scope(conn, "alice", role=role):
                    await conn.execute(cast(LiteralString, stmt))

        # Initial empty telemetry under restricted runtime role (no BYPASSRLS).
        initial = await read_operational_telemetry(conn, schema_name=schema, role=role)
        assert initial.queue_counts == {}
        assert initial.journal is not None
        assert (initial.journal.completed_deletions, initial.journal.unexported_deletions) == (0, 0)
        assert initial.maintenance is not None and initial.maintenance.status == "never_run"

        # Enqueue jobs for two tenants under runtime role; aggregate table reflects both tenants without user IDs.
        async with tenant_scope(conn, "alice", role=role):
            await enqueue(
                conn,
                NewJob(id="j-a1", user_id="alice", kind="semantic_extraction", idempotency_key="k-a1"),
                schema_name=schema,
            )
        async with tenant_scope(conn, "bob", role=role):
            await enqueue(
                conn,
                NewJob(id="j-b1", user_id="bob", kind="semantic_extraction", idempotency_key="k-b1"),
                schema_name=schema,
            )
            await enqueue(
                conn,
                NewJob(id="j-b2", user_id="bob", kind="index_rebuild", idempotency_key="k-b2"),
                schema_name=schema,
            )

        after_enqueue = await read_operational_telemetry(conn, schema_name=schema, role=role)
        assert after_enqueue.queue_counts == {
            ("semantic_extraction", "queued"): 2,
            ("index_rebuild", "queued"): 1,
        }

        # Status transition (queued -> dead_letter) and non-status update (attempts) keep exact counts.
        async with tenant_scope(conn, "bob", role=role):
            await conn.execute("UPDATE job SET attempts = attempts + 1 WHERE id = 'j-b1'")
            await conn.execute("UPDATE job SET status = 'dead_letter' WHERE id = 'j-b1'")
            await conn.execute("DELETE FROM job WHERE id = 'j-b2'")

        after_update = await read_operational_telemetry(conn, schema_name=schema, role=role)
        assert after_update.queue_counts == {
            ("semantic_extraction", "queued"): 1,
            ("semantic_extraction", "dead_letter"): 1,
        }

        # Erasure-journal lag (T-48): deletion increments unexported count; export_to_file clears lag to 0.
        async with tenant_scope(conn, "alice", role=role):
            await delete_memory(conn, "alice", scope="all", schema_name=schema, receipt_key=DELETION_KEY)

        before_export = await read_operational_telemetry(conn, schema_name=schema, role=role)
        assert before_export.journal is not None
        assert before_export.journal.completed_deletions == 1
        assert before_export.journal.unexported_deletions == 1
        assert before_export.journal.lag_seconds >= 0.0
        assert before_export.journal.last_export_timestamp_seconds == 0.0

        journal_file = tmp_path / "erasure-journal.jsonl"
        assert await export_to_file(conn, journal_file, key=DELETION_KEY, schema_name=schema) == 1
        after_export = await read_operational_telemetry(conn, schema_name=schema, role=role)
        assert after_export.journal is not None
        assert after_export.journal.completed_deletions == 1
        assert after_export.journal.exported_deletions == 1
        assert after_export.journal.unexported_deletions == 0
        assert after_export.journal.lag_seconds == 0.0
        assert after_export.journal.last_export_timestamp_seconds > 0.0

        # Maintenance dry-run leaves maintenance_status untouched; real run records healthy status.
        maint_settings = MaintenanceSettings(role=role, users=("alice", "bob"), schema=schema)
        await run_maintenance_once(conn, maint_settings, dry_run=True)
        after_dry = await read_operational_telemetry(conn, schema_name=schema, role=role)
        assert after_dry.maintenance is not None and after_dry.maintenance.status == "never_run"

        await run_maintenance_once(conn, maint_settings, dry_run=False)
        after_maint = await read_operational_telemetry(conn, schema_name=schema, role=role)
        assert after_maint.maintenance is not None
        assert after_maint.maintenance.status == "ok"
        assert after_maint.maintenance.healthy == 1
        assert after_maint.maintenance.runs_total == 1
        assert after_maint.maintenance.failures_total == 0
        assert after_maint.maintenance.failed_tenants == 0
        assert after_maint.maintenance.last_run_timestamp_seconds > 0.0

        # Deleting all jobs returns queue_metrics_aggregate to an empty snapshot.
        await conn.execute("DELETE FROM job")
        await conn.commit()
        after_delete = await read_operational_telemetry(conn, schema_name=schema, role=role)
        assert after_delete.queue_counts == {}

        # Rollback restores exact v40 catalog fingerprint and re-apply returns to current VERSION.
        if VERSION > 41:
            await conn.execute(cast(LiteralString, rollback_sql(from_version=VERSION, to_version=41)), prepare=False)
        await conn.execute(cast(LiteralString, rollback_sql(from_version=41, to_version=40)), prepare=False)
        await conn.commit()

        status = await runner.status()
        assert (status.state, status.version) == ("pending", 40)
        applied = await runner.apply()
        assert (applied.status.state, applied.status.version) == ("applied", VERSION)


async def test_migration_041_backfills_and_triggers_under_non_bypassrls_schema_owner() -> None:
    """Triggers must work even when the schema owner is NOSUPERUSER NOBYPASSRLS (FORCE RLS binds owners)."""
    import os

    from custom_memory_engine.config import TestDatabaseConfig
    from custom_memory_engine.schema.migrate import EXTENSIONS

    if not os.environ.get("CME_TEST_DATABASE_URL"):
        pytest.skip("CME_TEST_DATABASE_URL must explicitly name the disposable test database")
    admin_dsn = TestDatabaseConfig.from_environment().database_url.get_secret_value()
    async with await AsyncConnection.connect(admin_dsn, autocommit=True) as admin:
        for ext in EXTENSIONS:
            await admin.execute(
                sql.SQL("CREATE EXTENSION IF NOT EXISTS {} WITH SCHEMA public").format(sql.Identifier(ext))
            )

    schema = "cme_m41_owner_" + uuid4().hex[:10]
    async with ordinary_owner(schema) as owner_dsn:
        runner = MigrationRunner(MigrationConfig(database_url=SecretStr(owner_dsn), schema_name=schema))
        applied = await runner.apply()
        assert (applied.status.state, applied.status.version) == ("applied", VERSION)

        async with await AsyncConnection.connect(owner_dsn, autocommit=True) as conn:
            await conn.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema)))
            await conn.execute("SET timezone = 'UTC'")
            async with conn.transaction():
                await conn.execute("SELECT set_config('app.user_id', 'alice', true)")
                await conn.execute("INSERT INTO app_user VALUES ('alice', 'ext-alice', %s)", (T0,))
                await enqueue(
                    conn,
                    NewJob(id="j-owner-1", user_id="alice", kind="semantic_extraction", idempotency_key="ko-1"),
                    schema_name=schema,
                )
            # Even without BYPASSRLS on the owner, the trigger maintained queue_metrics_aggregate accurately.
            telemetry = await read_operational_telemetry(conn, schema_name=schema)
            assert telemetry.queue_counts == {("semantic_extraction", "queued"): 1}


async def test_job_counters_follow_transaction_lifecycle_order(database) -> None:  # noqa: F811
    _, schema = database
    async with connect(database) as first, connect(database, user="u2") as second:
        for conn, user in ((first, "u1"), (second, "u2")):
            await enqueue(
                conn,
                NewJob(id=user, user_id=user, kind="semantic_extraction", idempotency_key=user),
                schema_name=schema,
            )
        await second.execute("UPDATE job SET status = 'running' WHERE id = 'u2'")
        async with asyncio.TaskGroup() as tasks, first.transaction():
            # process_one holds both counters across two statements. complete_one must wait
            # for running without holding done, even when that bucket does not yet exist.
            await first.execute("UPDATE job SET status = 'running' WHERE id = 'u1'")
            tasks.create_task(second.execute("UPDATE job SET status = 'done' WHERE id = 'u2'"))
            async with asyncio.timeout(5):
                while True:
                    cursor = await first.execute(
                        "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", (second.info.backend_pid,)
                    )
                    if await cursor.fetchone() == (True,):
                        break
                    await asyncio.sleep(0.01)
            await first.execute("UPDATE job SET status = 'done' WHERE id = 'u1'")
        counts = await read_operational_telemetry(first, schema_name=schema)
        assert counts.queue_counts == {("semantic_extraction", "done"): 2}


async def test_custom_job_kinds_are_counted_without_publishing_free_text(database) -> None:  # noqa: F811
    _, schema = database
    async with connect(database) as conn:
        for kind in ("custom_one", "custom_two"):
            await enqueue(conn, NewJob(id=kind, user_id="u1", kind=kind, idempotency_key=kind), schema_name=schema)
        counts = await read_operational_telemetry(conn, schema_name=schema)
        assert counts.queue_counts == {("_unknown", "queued"): 2}
        await conn.execute("UPDATE job SET status = 'done' WHERE id = 'custom_one'")
        await conn.execute("DELETE FROM job WHERE id = 'custom_two'")
        counts = await read_operational_telemetry(conn, schema_name=schema)
        assert counts.queue_counts == {("_unknown", "done"): 1}

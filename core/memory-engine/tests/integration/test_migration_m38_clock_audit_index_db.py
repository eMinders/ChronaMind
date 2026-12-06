"""Verify the clock allocator's audit scans and migration 38's reversible catalog change."""

import logging
from typing import LiteralString, cast
from uuid import uuid4

import pytest
from psycopg import sql

from custom_memory_engine.clock.allocation import ALLOCATION_EXISTS, PRIOR_CLOCKS
from custom_memory_engine.schema.migrate import VERSION, MigrationConfig, MigrationRunner
from custom_memory_engine.security import provision_runtime_role, tenant_scope
from tests.integration.rollbacks import rollback_sql
from tests.integration.test_migration_m1 import connect, database  # noqa: F401

pytestmark = pytest.mark.integration
INDEX = "audit_event_clock_user_idx"


async def test_allocator_uses_the_clock_index_for_both_tenant_scoped_audit_reads(database) -> None:  # noqa: F811
    _, schema = database
    role = "cme_rt_" + uuid4().hex[:12]
    user = "tenant-64"
    audit = sql.Identifier(schema, "audit_event")
    memory = sql.Identifier(schema, "memory_version")
    async with connect(database) as conn:
        await conn.execute("""
            INSERT INTO app_user (id, external_ref, created_at)
            SELECT 'tenant-' || n, 'external-' || n, now() FROM generate_series(1, 128) AS n
        """)
        await conn.execute("""
            INSERT INTO audit_event (id, user_id, memory_ref, event_type, event_at, details)
            SELECT n || '-' || e, 'tenant-' || n, 'ref',
                   CASE WHEN e % 2 = 0 THEN 'clock_allocated' ELSE 'other_event' END,
                   now() + e * interval '1 second', jsonb_build_object('transaction_id', e::text)
            FROM generate_series(1, 128) AS n CROSS JOIN generate_series(1, 128) AS e
        """)
        await conn.execute("ANALYZE audit_event")
        await provision_runtime_role(conn, schema, role)
        async with tenant_scope(conn, user, role=role):
            assert await (await conn.execute("SHOW enable_seqscan")).fetchone() == ("on",)
            for query, params in (
                (ALLOCATION_EXISTS.format(audit=audit), (user, "missing")),
                (PRIOR_CLOCKS.format(audit=audit, memory=memory), (user, user, user)),
            ):
                cursor = await conn.execute(
                    sql.SQL("EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF, SUMMARY OFF) ") + query, params
                )
                plan = "\n".join(row[0] for row in await cursor.fetchall())
                logging.getLogger(__name__).info("%s", plan)
                assert INDEX in plan, plan
                assert "Index Cond: (user_id =" in plan, plan
                assert "Seq Scan on audit_event" not in plan, plan


async def test_clock_index_rollback_restores_previous_catalog_and_preserves_receipts(database) -> None:  # noqa: F811
    config, schema = database
    runner = MigrationRunner(MigrationConfig(database_url=config.database_url, schema_name=schema))
    async with connect(database) as conn:
        if VERSION > 38:
            await conn.execute(cast(LiteralString, rollback_sql(from_version=VERSION, to_version=38)), prepare=False)
        index_exists = "SELECT to_regclass(%s) IS NOT NULL"
        assert await (await conn.execute(index_exists, (INDEX,))).fetchone() == (True,)
        await conn.execute("INSERT INTO audit_event VALUES ('receipt','u1','ref','clock_allocated',now(),'{}')")
        await conn.execute(cast(LiteralString, rollback_sql(from_version=38, to_version=37)), prepare=False)
        assert await (await conn.execute(index_exists, (INDEX,))).fetchone() == (False,)
        status = await runner.status()
        assert (status.state, status.version) == ("pending", 37)
        assert (await runner.apply()).status.state == "applied"
        assert await (await conn.execute(index_exists, (INDEX,))).fetchone() == (True,)
        assert await (await conn.execute("SELECT id FROM audit_event")).fetchall() == [("receipt",)]

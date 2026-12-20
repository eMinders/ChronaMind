"""Verify migration 42 admits paper evidence and rolls back to the exact v41 catalog."""

from __future__ import annotations

from typing import LiteralString, cast

import pytest

from custom_memory_engine.schema.migrate import VERSION, MigrationConfig, MigrationRunner
from tests.integration.rollbacks import rollback_sql
from tests.integration.test_migration_m1 import connect, database  # noqa: F401

pytestmark = pytest.mark.integration


async def test_migration_042_rolls_back_to_the_recorded_v41_catalog(database) -> None:  # noqa: F811
    config, schema = database
    runner = MigrationRunner(MigrationConfig(database_url=config.database_url, schema_name=schema))

    async with connect(database) as conn:
        assert VERSION == 42
        recorded = await conn.execute("SELECT catalog_sha256 FROM _cme_schema_migrations WHERE version = %s", (41,))
        recorded_row = await recorded.fetchone()
        assert recorded_row is not None
        recorded_hash = recorded_row[0]

        await conn.execute(cast(LiteralString, rollback_sql(from_version=42, to_version=41)), prepare=False)
        await conn.commit()

        assert await runner._catalog(conn) == recorded_hash
        status = await runner.status()
        assert (status.state, status.version) == ("pending", 41)

        applied = await runner.apply()
        assert (applied.status.state, applied.status.version) == ("applied", 42)

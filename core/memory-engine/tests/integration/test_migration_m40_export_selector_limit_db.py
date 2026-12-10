"""Verify migration 40: export_snapshot.scope_paths admits 16 selectors and rolls back cleanly."""

from __future__ import annotations

from typing import LiteralString, cast

import pytest
from psycopg.errors import CheckViolation

from custom_memory_engine.schema.migrate import VERSION, MigrationConfig, MigrationRunner
from tests.integration.rollbacks import rollback_sql
from tests.integration.test_migration_m1 import connect, database  # noqa: F401

pytestmark = pytest.mark.integration


async def test_migration_040_admits_16_export_selectors_and_rolls_back_atomically(database) -> None:  # noqa: F811
    config, schema = database
    runner = MigrationRunner(MigrationConfig(database_url=config.database_url, schema_name=schema))
    sixteen = [f"/u/alice/s{i}/" for i in range(16)]
    seventeen = [*sixteen, "/u/alice/s16/"]
    async with connect(database) as conn:
        await conn.execute("INSERT INTO app_user (id, external_ref, created_at) VALUES ('alice', 'ext-alice', now())")
        if VERSION > 40:
            await conn.execute(cast(LiteralString, rollback_sql(from_version=VERSION, to_version=40)), prepare=False)
        await conn.execute("SELECT set_config('app.user_id', 'alice', false)")

        # 16 selectors succeed under migration 40.
        await conn.execute(
            "INSERT INTO export_snapshot (id, user_id, captured_epoch, artifact_count, manifest_digest, "
            "artifact_ids, scope_paths) VALUES ('exp-16', 'alice', 0, 0, repeat('a', 64), '[]'::jsonb, %s)",
            (sixteen,),
        )

        # 17 selectors are still refused by the CHECK constraint.
        with pytest.raises(CheckViolation):
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO export_snapshot (id, user_id, captured_epoch, artifact_count, manifest_digest, "
                    "artifact_ids, scope_paths) VALUES ('exp-17', 'alice', 0, 0, repeat('b', 64), '[]'::jsonb, %s)",
                    (seventeen,),
                )

        # Rollback refuses while a >8-selector manifest exists (restored CHECK rejects atomically).
        with pytest.raises(CheckViolation):
            async with conn.transaction():
                await conn.execute(cast(LiteralString, rollback_sql(from_version=40, to_version=39)), prepare=False)

        # Removing the user cascades the 16-selector manifest; rollback then restores exact v39 catalog.
        await conn.execute("DELETE FROM app_user WHERE id = 'alice'")
        await conn.execute(cast(LiteralString, rollback_sql(from_version=40, to_version=39)), prepare=False)
        await conn.commit()

        status = await runner.status()
        assert (status.state, status.version) == ("pending", 39)
        applied = await runner.apply()
        assert (applied.status.state, applied.status.version) == ("applied", VERSION)

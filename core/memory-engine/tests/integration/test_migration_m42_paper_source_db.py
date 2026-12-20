"""Verify migration 42 admits paper evidence and rolls back to the exact v41 catalog."""

from __future__ import annotations

from typing import LiteralString, cast

import pytest
from psycopg import sql
from psycopg.errors import RaiseException

from custom_memory_engine.engine.hybrid import vector_literal
from custom_memory_engine.schema.migrate import VERSION, MigrationConfig, MigrationRunner
from tests.integration.rollbacks import rollback_sql
from tests.integration.test_migration_m1 import connect, database  # noqa: F401

pytestmark = pytest.mark.integration


async def test_migration_042_rolls_back_to_the_recorded_v41_catalog(database) -> None:  # noqa: F811
    config, schema = database
    runner = MigrationRunner(MigrationConfig(database_url=config.database_url, schema_name=schema))

    async with connect(database) as conn:
        recorded = await conn.execute("SELECT catalog_sha256 FROM _cme_schema_migrations WHERE version = %s", (41,))
        recorded_row = await recorded.fetchone()
        assert recorded_row is not None
        recorded_hash = recorded_row[0]

        await conn.execute(cast(LiteralString, rollback_sql(from_version=VERSION, to_version=41)), prepare=False)
        await conn.commit()

        assert await runner._catalog(conn) == recorded_hash
        status = await runner.status()
        assert (status.state, status.version) == ("pending", 41)

        applied = await runner.apply()
        assert (applied.status.state, applied.status.version) == ("applied", VERSION)


async def test_migration_043_refuses_vector_loss_and_explicit_discard_restores_pairing(database) -> None:  # noqa: F811
    config, schema = database
    runner = MigrationRunner(MigrationConfig(database_url=config.database_url, schema_name=schema))
    vector = vector_literal([1.0] + [0.0] * 383)
    async with connect(database) as conn:
        async with conn.transaction():
            await conn.execute(
                "INSERT INTO entity (id, user_id, scope_path, canonical_name, entity_type, aliases, embedding_384, "
                "embedding_model) VALUES ('e-m43', 'u1', '/u/u1/', 'm43 rollback test', 'person', '{}', "
                "%s::halfvec(384), 'old/384')",
                (vector,),
            )
            await conn.execute(
                "INSERT INTO artifact_provenance (id, user_id, artifact_kind, artifact_id, origin_kind, created_by) "
                "VALUES ('ap-e-m43', 'u1', 'entity', 'e-m43', 'tier_c_call', 'u1')"
            )
        down = cast(LiteralString, rollback_sql(from_version=VERSION, to_version=42))
        for setting in (None, "other"):
            with pytest.raises(RaiseException, match="m43_rollback_refused_entity_vectors_exist"):
                async with conn.transaction():
                    if setting is not None:
                        await conn.execute(sql.SQL("SET LOCAL cme.rollback_discard = {}").format(sql.Literal(setting)))
                    await conn.execute(down, prepare=False)
        async with conn.transaction():
            await conn.execute("SET LOCAL cme.rollback_discard = 'entity_embedding_slots'")
            await conn.execute(down, prepare=False)
        row = await conn.execute("SELECT embedding_model FROM entity WHERE id = 'e-m43'")
        assert await row.fetchone() == (None,)
    assert (await runner.apply()).status.version == VERSION

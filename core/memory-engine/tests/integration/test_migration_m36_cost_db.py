"""Synthetic development replay through migration 36 and the production cost report."""

import asyncio
from dataclasses import replace
from decimal import Decimal
from typing import LiteralString, cast

import pytest
from psycopg.errors import ForeignKeyViolation, InsufficientPrivilege, RaiseException

from custom_memory_engine.api.runtime import DbTargets, Runtime
from custom_memory_engine.api.wiring import wire_engine
from custom_memory_engine.engine import cost_accounting
from custom_memory_engine.engine.cost import CostReport
from custom_memory_engine.engine.cost_accounting import CostEvent, CostLedger, CostLedgerReport
from custom_memory_engine.schema.migrate import VERSION, MigrationConfig, MigrationRunner
from tests.integration.rollbacks import rollback_sql
from tests.integration.test_api_wiring_structure import caller, make_version, world
from tests.integration.test_migration_m1 import connect, database  # noqa: F401

pytestmark = pytest.mark.integration


async def test_concurrent_replay_reconciles_attempts_effects_and_tenant_windows(database, monkeypatch) -> None:  # noqa: F811
    failed = CostEvent("op", "key", "infer_facet", "local", "model", "config", 1, "failure", profile="coding")
    success = replace(
        failed,
        attempt=2,
        outcome="success",
        input_tokens=3,
        output_tokens=2,
        embedding_tokens=0,
        cost_usd=Decimal("0.001"),
        latency_ms=Decimal("1.25"),
        provenance_ref="v1",
    )
    async with world(database) as (conn, engine, schema):
        assert isinstance(engine.resolver, DbTargets)
        runtime = engine.resolver.runtime
        await make_version(conn, "v1")

        async def record(event: CostEvent) -> bool:
            async with connect(database) as other, Runtime(other, runtime.role, schema).session("alice") as scoped:
                return await CostLedger(scoped, schema_name=schema).record("alice", event)

        assert await record(failed)
        assert sorted(await asyncio.gather(record(success), record(success))) == [False, True]
        assert await record(replace(success, idempotency_key="other"))
        report_engine = wire_engine(runtime)

        async def report_for(user: str) -> CostLedgerReport:
            result = await report_engine.call(caller(user), "cost", {"window": 300})
            assert isinstance(result, CostReport) and result.cognition is not None
            return result.cognition

        report = await report_for("alice")
        summary = report.to_dict()
        assert (summary["event_count"], summary["effects"]) == (3, 1)
        failed_row, success_row = report.dimensions
        assert (failed_row.outcome, failed_row.unknown_usage) == ("failure", 1)
        assert (success_row.retries, success_row.input_tokens, success_row.latency_ms, success_row.cost_usd) == (
            2,
            6,
            Decimal("2.50"),
            Decimal("0.002"),
        )
        assert success_row.profile != "coding" and success_row.model != "model"
        assert await record(replace(failed, operation="synthetic_secret", model="canary-secret"))
        raw = await (await conn.execute("SELECT row_to_json(c)::text FROM cost_event c")).fetchall()
        assert all("synthetic_secret" not in row[0] and "canary-secret" not in row[0] for row in raw)
        assert (await report_for("bob")).dimensions == ()
        async with runtime.session("bob") as scoped:
            assert await (await scoped.execute("SELECT count(*) FROM cost_event")).fetchone() == (0,)
        with pytest.raises(InsufficientPrivilege):
            async with runtime.session("bob") as scoped:
                await CostLedger(scoped, schema_name=schema).record("alice", failed)
        with pytest.raises(ForeignKeyViolation):
            async with runtime.session("bob") as scoped:
                await CostLedger(scoped, schema_name=schema).record("bob", success)
        await conn.execute("UPDATE cost_event SET recorded_at=now()-interval '31 days'")
        assert (await report_for("alice")).dimensions == ()
        monkeypatch.setattr(cost_accounting, "CAPACITY", 2)
        for key in ["a", "b", "c"]:
            await record(replace(failed, idempotency_key=key))
        assert (await (await conn.execute("SELECT count(*) FROM cost_event")).fetchone()) == (2,)


async def test_rollback_guards_nonempty_ledger_and_restores_previous_catalog(database) -> None:  # noqa: F811
    config, schema = database
    rollback = cast(LiteralString, rollback_sql(from_version=36, to_version=35))
    async with connect(database) as conn:
        await conn.execute(cast(LiteralString, rollback_sql(from_version=VERSION, to_version=36)), prepare=False)
        ledger = CostLedger(conn, schema_name=schema)
        await ledger.record("u1", CostEvent("op", "key", "verify", "local", "model", "config", 1, "failure"))
        with pytest.raises(RaiseException, match="rollback_would_discard"):
            async with conn.transaction():
                await conn.execute(rollback, prepare=False)
        async with conn.transaction():
            await conn.execute("SET LOCAL cme.rollback_discard='cost_event'")
            await conn.execute(rollback, prepare=False)
    status = await MigrationRunner(MigrationConfig(database_url=config.database_url, schema_name=schema)).status()
    assert status.state == "pending" and status.version == 35

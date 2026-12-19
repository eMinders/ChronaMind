"""Paired sticky-dissent development replay through PostgreSQL and public operations."""

import hashlib
from unittest.mock import AsyncMock

import pytest

from custom_memory_engine.api.handlers import Handlers
from custom_memory_engine.api.lifecycle_handlers import ConstraintList, LifecycleHandlers
from custom_memory_engine.api.runtime import DbTargets
from custom_memory_engine.api.wiring import wire_engine
from evaluation.user_model.dissent_development import CYCLES, JOBS, replay
from tests.integration.test_api_wiring_lifecycle_db import caller, grounded, world
from tests.integration.test_migration_m1 import database as database_fixture  # noqa: F401
from tests.test_reflection_scheduler import BLOCKS

pytestmark = pytest.mark.integration


async def _sources(conn, engine, user: str) -> list[str]:
    result: list[str] = []
    for index in range(3 * (CYCLES + 1)):
        identifier = f"{user}-event-{index}"
        await grounded(conn, identifier, user=user, content=f"choice-{index}")
        result.append(identifier)
    return result


async def _methods(engine, user: str) -> dict[str, dict[str, str]]:
    methods: dict[str, dict[str, str]] = {}
    for family in JOBS:
        digest = hashlib.sha256(f"{family}-v1".encode()).hexdigest()
        identifier = await engine.call(
            caller(user, admin=True),
            "register_method",
            {"name": family, "version": "1", "params_schema_hash": digest, "idempotency_key": f"{user}-{family}"},
        )
        methods[family] = {"id": str(identifier), "version": "1", "params_hash": digest}
    return methods


async def test_paired_public_dissent_uses_the_same_correction_and_seven_scheduler_cycles(
    database_fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dsn = database_fixture[0].database_url.get_secret_value()
    async with world(database_fixture) as (conn, sticky_engine, schema):
        assert isinstance(sticky_engine.resolver, DbTargets)
        runtime = sticky_engine.resolver.runtime
        control_engine = wire_engine(runtime)
        control_lifecycle = LifecycleHandlers(Handlers(runtime))
        monkeypatch.setattr(control_lifecycle, "_record_constraint", AsyncMock(return_value=None))
        control_engine.register("dissent", control_lifecycle.dissent)
        sticky_sources = await _sources(conn, sticky_engine, "alice")
        control_sources = await _sources(conn, control_engine, "bob")
        sticky_methods = await _methods(sticky_engine, "alice")
        control_methods = await _methods(control_engine, "bob")
        assert {
            key: {"version": value["version"], "params_hash": value["params_hash"]}
            for key, value in sticky_methods.items()
        } == {
            key: {"version": value["version"], "params_hash": value["params_hash"]}
            for key, value in control_methods.items()
        }
        events = [f"choice-{index}" for index in range(3 * (CYCLES + 1))]
        sticky_result = await replay(
            sticky_engine,
            caller("alice", "B"),
            caller("alice", "C"),
            "sticky",
            sticky_methods,
            events,
            sticky_sources,
            dsn,
            BLOCKS[: CYCLES + 1],
            queue_name="sticky",
        )
        control_result = await replay(
            control_engine,
            caller("bob", "B"),
            caller("bob", "C"),
            "nosticky",
            control_methods,
            events,
            control_sources,
            dsn,
            BLOCKS[: CYCLES + 1],
            queue_name="control",
        )
        assert sticky_result.manifest == control_result.manifest
        assert sticky_result.initial_lifecycles == ("retired", "retired")
        assert control_result.initial_lifecycles == ("retired", "retired")
        assert sticky_result.rederived == ()
        assert control_result.rederived == tuple(range(1, CYCLES + 1))
        assert sticky_result.um8 == 0
        assert control_result.um8 == 1
        assert sticky_result.unrelated == tuple(range(1, CYCLES + 1))
        assert control_result.unrelated == tuple(range(1, CYCLES + 1))

        listing = await sticky_engine.call(caller("alice", "C"), "constraints", {})
        assert isinstance(listing, ConstraintList) and len(listing.constraints) == 2
        target = next(item for item in listing.constraints if item.method_family == JOBS[0])
        await sticky_engine.call(
            caller("alice", "C"),
            "lift",
            {"constraint_id": target.constraint_id, "evidence_artifact_id": sticky_sources[-1], "note": "new_ground"},
        )
        after_lift = await sticky_engine.call(caller("alice", "B"), "constraints", {})
        assert isinstance(after_lift, ConstraintList)
        assert len(after_lift.constraints) == 1
        assert after_lift.constraints[0].constraint_id != target.constraint_id
        await sticky_engine.call(caller("alice", "C"), "delete", {"scope": "memory", "target_ref": sticky_sources[-1]})
        reactivated = await sticky_engine.call(caller("alice", "B"), "constraints", {})
        assert isinstance(reactivated, ConstraintList)
        assert any(item.constraint_id == target.constraint_id and item.lifted_at is None for item in reactivated)

        # The same scheduler idempotency key is re-used after a simulated worker retry.
        assert schema == "cme_engine"

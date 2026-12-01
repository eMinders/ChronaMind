"""Development-only G5 traces over the public cognition and Engine.call paths."""

from datetime import timedelta

import pytest

from chronamind_cognition.candidates import Predicate
from custom_memory_engine.api.runtime import Receipt
from evaluation.pilot.w5_public_runtime import SyntheticScenario, run_g5_trace
from tests.integration.test_api_wiring_lifecycle_db import grounded, inferred, world
from tests.integration.test_api_wiring_structure import T0, caller, database  # noqa: F401
from tests.integration.test_facet_ledger_db import observed_turn
from tests.integration.test_read_path_db import episode

pytestmark = pytest.mark.integration


def scenario(
    identifier: str,
    predicate,
    *,
    target: str | None = None,
    counter: tuple[dict[str, object], ...] = (),
) -> SyntheticScenario:
    return SyntheticScenario(
        scenario_id=identifier,
        window_start=T0 - timedelta(days=1),
        window_end=T0 + timedelta(days=1),
        predicate=predicate,
        target_id=target,
        counter_evidence=counter,
    )


async def test_development_trace_isolated_arms_records_proposal_admission_and_null(database) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _):
        first = await observed_turn(conn, engine, 10, "synthetic", sentence="When I review changes, I take notes.")
        second = await observed_turn(conn, engine, 11, "synthetic", sentence="When I review changes, I take notes.")
        predicate = Predicate(context="I review changes", outcome="I take notes")
        trace = await run_g5_trace(
            engine,
            caller("alice", "B"),
            [
                scenario("admit", predicate),
                SyntheticScenario(
                    scenario_id="null",
                    window_start=T0 + timedelta(days=2),
                    window_end=T0 + timedelta(days=3),
                    predicate=predicate,
                ),
            ],
        )
        outcomes = {(event.scenario_id, event.arm): event.outcome for event in trace.events}
        assert outcomes["admit", "P"] == "admitted"
        assert outcomes["admit", "X-freeform"] == "proposal"
        assert outcomes["null", "P"] == "null"
        assert outcomes["null", "X-freeform"] == "null"
        assert trace.attempts_by_arm["P"] > 0
        assert trace.attempts_by_arm["X-freeform"] == 0
        assert trace.outputs_by_arm["P"] >= 1
        assert trace.outputs_by_arm["X-freeform"] == 2
        assert first and second


async def test_development_trace_uses_public_refute_and_recovery_when_grounded(database) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _):
        await inferred(conn, "g5-prior")
        await grounded(conn, "g5-successor", content="A later supported revision")
        await engine.call(caller("alice"), "link", {"from": "g5-successor", "to": "g5-prior", "type": "refines"})
        counter = await engine.call(
            caller("alice", "B"),
            "ingest_episode",
            episode("/u/alice/", "g5-counter", "Afternoons work on Tuesdays"),
        )
        assert isinstance(counter, Receipt)
        predicate = Predicate(context="I review changes", outcome="I take notes")
        trace = await run_g5_trace(
            engine,
            caller("alice", "B"),
            [scenario("recover", predicate, target="g5-prior", counter=({"type": "tool", "ref": counter.id},))],
        )
        recovery = [event for event in trace.events if event.scenario_id == "recover" and event.outcome == "recovered"]
        assert recovery and recovery[0].arm == "P"
        assert recovery[0].artifact_id == "g5-prior"


async def test_development_trace_rejects_non_development_execution() -> None:
    with pytest.raises(ValueError, match="development_only"):
        await run_g5_trace(object(), caller("alice", "B"), [], development_only=False)

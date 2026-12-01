"""UM-010 counts source decisions under the runtime role, including the actual speaker."""

from datetime import timedelta

import pytest
from psycopg import AsyncConnection

from chronamind_cognition.facets import infer_facet
from custom_memory_engine.api.entry import Engine, EntryError
from custom_memory_engine.api.facet_predicate import FacetPredicate
from custom_memory_engine.api.lifecycle_handlers import ConstraintList
from custom_memory_engine.api.read_handlers import Artifact
from custom_memory_engine.api.runtime import DbTargets, Receipt, Rejected
from custom_memory_engine.api.wiring import wire_engine
from custom_memory_engine.engine.abstraction_ledger import LedgerError
from custom_memory_engine.engine.cost import CostReport
from custom_memory_engine.engine.cost_accounting import CostLedger, CostLedgerReport
from custom_memory_engine.engine.facet_ledger import derive_facet_ledger
from custom_memory_engine.engine.statistics import ArtifactStats
from custom_memory_engine.grounding.sources import canonical_hash
from custom_memory_engine.profile import ExpiryPolicy
from tests.integration.test_api_wiring_structure import T0, caller, database, rows, world  # noqa: F401
from tests.integration.test_infer_db import method, wire
from tests.integration.test_read_path_db import CODING_PROFILE
from tests.test_facet_inference import CASES

pytestmark = pytest.mark.integration
SCOPE = "/u/alice/"
PREDICATE = FacetPredicate(facet="preference", slot="context_0", value="blue")


async def observed_turn(
    conn: AsyncConnection,
    engine: Engine,
    index: int,
    color: str,
    *,
    role: str = "user",
    rendered: str | None = None,
    duplicate_turn: str | None = None,
    sentence: str | None = None,
) -> str:
    sentence = sentence or f"For context_0, I went with action_0_{color}."
    turn_id = duplicate_turn or f"choice-{index}"
    if duplicate_turn is None:
        await conn.execute(
            "INSERT INTO turn (id,session_id,user_id,sequence_no,role,content,occurred_at) "
            "VALUES (%s,'s-alice','alice',%s,%s,%s,%s)",
            (turn_id, index + 2, role, sentence, T0),
        )
    receipt = await engine.call(
        caller("alice"),
        "ingest_episode",
        dict(
            scope=SCOPE,
            source=dict(type="turn", ref=turn_id, span=sentence, content_hash=canonical_hash(sentence)),
            content=rendered or sentence,
            event_time=T0.isoformat(),
            idempotency_key=f"episode-{index}",
        ),
    )
    assert isinstance(receipt, Receipt)
    return receipt.id


async def test_grounded_current_distinct_user_turns_supply_the_three_states_and_all_provenance(database) -> None:  # noqa: F811
    async with world(database) as (conn, engine, schema):
        wire(engine)
        ids = [
            await observed_turn(conn, engine, i, color)
            for i, color in enumerate(("blue", "green", "blue", "blue", "noise"))
        ]
        assistant = await observed_turn(conn, engine, 6, "blue", role="assistant")
        duplicate = await observed_turn(conn, engine, 7, "blue", duplicate_turn="choice-0")
        misquoted = await observed_turn(conn, engine, 8, "green", rendered="For context_0, I went with action_0_blue.")
        assert isinstance(engine.resolver, DbTargets)
        runtime = engine.resolver.runtime

        async def ledger(user: str, sources: list[str]):
            async with runtime.session(user) as connection:
                return await derive_facet_ledger(
                    connection,
                    user,
                    sources,
                    predicate=PREDICATE,
                    scope_path=SCOPE,
                    read_set=caller(user, "B").read_set,
                    schema_name=schema,
                )

        # world() pins the read clock before the new versions' recorded ranges.
        with pytest.raises(LedgerError, match="insufficient_evidence"):
            await ledger("alice", ids)
        await conn.execute("SELECT set_config('app.clock', '', false)")
        result = await ledger("alice", ids)
        assert (result.support, result.counter, result.undetermined, result.opportunity) == (3, 1, 1, 5)
        assert set(result.derivation_sources) == set(ids)
        for sources, reason in (
            ([ids[0], assistant], "insufficient_evidence"),
            ([ids[0], duplicate], "insufficient_evidence"),
            ([ids[0], misquoted], "facet_source_mismatch"),
            ([ids[0], ids[1]], "insufficient_evidence"),
        ):
            with pytest.raises(LedgerError, match=reason):
                await ledger("alice", sources)
        with pytest.raises(LedgerError, match="insufficient_evidence"):
            await ledger("bob", ids)


async def test_public_typed_inference_replays_expires_obeys_specific_dissent_and_erases_with_its_source(
    database,  # noqa: F811
) -> None:
    async with world(database) as (conn, initial, _schema):
        assert isinstance(initial.resolver, DbTargets)
        profile = CODING_PROFILE.model_copy(
            update={"facets": ("preference",), "abstraction_expiry": ExpiryPolicy(days_by_facet={"preference": 7})}
        )
        runtime = initial.resolver.runtime
        engine = wire_engine(runtime, profile=profile, ledger=CostLedger(conn, schema_name=runtime.schema_name))
        ref = await method(engine)
        alice, agent = caller("alice"), caller("alice", "B")
        blue = [await observed_turn(conn, engine, i, "blue") for i in range(3)]
        green = [await observed_turn(conn, engine, i, "green") for i in range(3, 5)]
        await conn.execute("SELECT set_config('app.clock', '', false)")

        async def infer(ids: list[str]) -> object:
            return await infer_facet(engine, agent, scope=SCOPE, slot="context_0", source_ids=ids, method=ref)

        stored = await infer(blue[:2])
        assert isinstance(stored, Receipt)
        assert stored.effect == "inferred" and await infer(blue[:2]) == stored
        get = {"artifact_id": stored.id}
        artifact = await engine.call(agent, "get", get)
        assert isinstance(artifact, Artifact) and (artifact.kind, artifact.channel, artifact.lifecycle) == (
            "abstraction",
            "hypotheses",
            "inferred",
        )
        stats = await engine.call(agent, "stats", get)
        assert isinstance(stats, ArtifactStats) and stats.confidence is not None and 0 < stats.confidence < 0.9
        assert (stats.support_count, stats.counter_count, stats.undetermined_count, stats.opportunity_count) == (
            2,
            0,
            0,
            2,
        )
        assert set(stats.support_ids) == set(blue[:2]) and stats.expires_at is not None
        assert abs((stats.expires_at - stored.recorded_at) - timedelta(days=7)) < timedelta(seconds=1)
        with pytest.raises(EntryError, match="forbidden"):
            await engine.call(caller("bob", "B"), "get", get)
        await conn.execute("SELECT set_config('app.clock', %s, false)", (stats.expires_at.isoformat(),))
        expired = await engine.call(agent, "get", get)
        assert isinstance(expired, Artifact) and expired.channel == "hypotheses"
        await conn.execute("SELECT set_config('app.clock', '', false)")
        await engine.call(alice, "dissent", get)
        constraints = await engine.call(agent, "constraints", {})
        assert isinstance(constraints, ConstraintList) and [item.predicate_key for item in constraints] == [
            PREDICATE.key
        ]
        blocked = await infer(blue)
        assert isinstance(blocked, Rejected) and blocked.reason_code == "negative_constraint_active"
        changed = await infer(green)
        assert isinstance(changed, Receipt) and changed.id != stored.id
        report = await engine.call(agent, "cost", {})
        assert isinstance(report, CostReport) and isinstance(report.cognition, CostLedgerReport)
        assert (report.cognition.event_count, report.cognition.successes, report.cognition.failures) == (3, 2, 1)
        assert report.cognition.input_tokens == report.cognition.output_tokens == 0
        assert report.cognition.latency_ms > 0
        assert {d.operation for d in report.cognition.dimensions} == {"infer_facet"}
        ((memory_key,),) = await rows(conn, "SELECT memory_key FROM memory_version WHERE id = %s", (green[0],))
        await engine.call(alice, "delete", {"scope": "memory", "target_ref": memory_key})
        with pytest.raises(EntryError, match="forbidden"):
            await engine.call(agent, "get", {"artifact_id": changed.id})
        with pytest.raises(EntryError, match="forbidden"):
            await infer(green)


async def test_all_six_facets_write_only_scoped_hypotheses_with_expiry_and_provenance(database) -> None:  # noqa: F811
    async with world(database) as (conn, initial, _schema):
        assert isinstance(initial.resolver, DbTargets)
        engine = wire_engine(initial.resolver.runtime)
        ref = await method(engine)
        await conn.execute("SELECT set_config('app.clock', '', false)")
        sources: list[str] = []
        for index, (facet, slot, value, sentence) in enumerate(CASES):
            sources = [await observed_turn(conn, engine, index * 2 + i, "", sentence=sentence) for i in range(2)]
            receipt = await infer_facet(
                engine, caller("alice", "B"), scope=SCOPE, slot=slot, source_ids=sources, method=ref
            )
            assert isinstance(receipt, Receipt)
            ((stored_facet, key, scope),) = await rows(
                conn, "SELECT um_facet,semantic_slot,scope_path FROM memory_version WHERE id=%s", (receipt.id,)
            )
            assert (stored_facet, key, scope) == (facet, f"{facet}.{slot}.{value}", SCOPE)
            stats = await engine.call(caller("alice", "B"), "stats", {"artifact_id": receipt.id})
            assert (
                isinstance(stats, ArtifactStats)
                and stats.expires_at is not None
                and stats.verification == "unverified"
            )
            assert set(stats.support_ids) == set(sources)
        args = dict(
            scope=SCOPE, method=ref, sources=sources, statement="A neutral description", idempotency_key="deny"
        )
        refused = await engine.call(
            caller("alice", "B"),
            "infer",
            {**args, "predicate": {"facet": "context", "slot": "religion", "value": "x"}},
        )
        assert isinstance(refused, Rejected) and refused.reason_code == "protected_attribute_refused"
        assert await rows(conn, "SELECT COUNT(*) FROM memory_version WHERE kind='abstraction'") == [(6,)]

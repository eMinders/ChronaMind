"""UM-010 counts source decisions under the runtime role, including the actual speaker."""

import pytest
from psycopg import AsyncConnection

from custom_memory_engine.api.entry import Engine
from custom_memory_engine.api.facet_predicate import FacetPredicate
from custom_memory_engine.api.runtime import DbTargets, Receipt
from custom_memory_engine.engine.abstraction_ledger import LedgerError
from custom_memory_engine.engine.facet_ledger import derive_facet_ledger
from custom_memory_engine.grounding.sources import canonical_hash
from tests.integration.test_api_wiring_structure import T0, caller, database, world  # noqa: F401
from tests.integration.test_infer_db import wire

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
) -> str:
    sentence = f"For context_0, I went with action_0_{color}."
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

"""Exercise facet routing, decay and renewal through the production composition."""

from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from psycopg import AsyncConnection

from chronamind_cognition.facets import infer_facet
from chronamind_cognition.personalization import personalization_context, recommend_option
from custom_memory_engine.api.entry import CallerContext, Engine, EntryError
from custom_memory_engine.api.facet_predicate import FacetPredicate
from custom_memory_engine.api.read_handlers import Artifact, QueryResult
from custom_memory_engine.api.runtime import Receipt
from custom_memory_engine.engine.statistics import ArtifactStats
from research.benchmarks.own_U.generator import generate_suite_u
from tests.integration.test_api_wiring_lifecycle_db import inferred, record, world
from tests.integration.test_api_wiring_structure import caller, database, forbidden, rows  # noqa: F401
from tests.integration.test_facet_ledger_db import observed_turn
from tests.integration.test_heldout_admission_db import BLUE, OTHER, START, _episode
from tests.integration.test_infer_db import method

pytestmark = pytest.mark.integration


SCOPE = "/u/alice/"
PREDICATE = FacetPredicate(facet="preference", slot="context_0", value="blue")


async def discovery(conn: AsyncConnection, engine: Engine, ctx: CallerContext) -> tuple[str, list[str]]:
    """Give the public infer operation 40 distinct grounded witnesses for its discovery bound."""
    await conn.execute("SELECT set_config('app.clock', '', false)")
    support = [await _episode(conn, engine, i, -100, BLUE) for i in range(40)]
    target = await engine.call(
        ctx,
        "infer",
        dict(
            scope=SCOPE,
            method=await method(engine),
            sources=support,
            statement=PREDICATE.statement,
            predicate=PREDICATE.model_dump(),
            idempotency_key="routing-discovery",
        ),
    )
    assert isinstance(target, Receipt)
    return target.id, support


async def validation_slice(
    conn: AsyncConnection,
    engine: Engine,
    target: str,
    support: list[str],
    *,
    first_week: int,
    offset: int = 100,
) -> dict[str, object]:
    """Generate 80 in-context weeks and eight comparable outside-context weeks in a fresh window."""
    first_id = offset
    held = [await _episode(conn, engine, first_id + i, first_week + i, BLUE) for i in range(80)]
    controls = [await _episode(conn, engine, first_id + 80 + i, first_week + 80 + i, OTHER) for i in range(8)]
    return record(
        target,
        held_out_split_id=f"split-{first_id}",
        negative_control_slice_id=f"control-{first_id}",
        support_window=[(START + timedelta(weeks=i)).isoformat() for i in (-100, -99)],
        held_out_window=[(START + timedelta(weeks=i)).isoformat() for i in (first_week, first_week + 88)],
        support_artifact_ids=support,
        held_out_artifact_ids=held,
        negative_control_artifact_ids=controls,
    )


async def test_the_public_ladder_demotes_at_expiry_and_requires_new_ground_for_renewal(database) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _schema):
        ctx = replace(caller("alice", "B"), verification_family_limit=12)
        target, support = await discovery(conn, engine, ctx)
        args = {"artifact_id": target}
        item = await engine.call(ctx, "get", args)
        assert isinstance(item, Artifact) and item.allowed_uses == ("form",)
        assert await recommend_option(engine, ctx, scope=SCOPE, slot="context_0") is None
        split = await validation_slice(conn, engine, target, support, first_week=-99)
        for change, reason in [
            ({"negative_control_artifact_ids": []}, "negative_control_artifacts_required"),
            (
                {
                    "held_out_artifact_ids": split["negative_control_artifact_ids"],
                    "negative_control_artifact_ids": split["held_out_artifact_ids"],
                },
                "verification_control_invalid",
            ),
        ]:
            refusal = await forbidden(engine, ctx, "verify", {**args, "verification": {**split, **change}})
            assert refusal.detail == reason
            assert await personalization_context(engine, ctx, scope=SCOPE, use="decision_support") == ()
        await engine.call(ctx, "verify", {**args, "verification": split})
        item = await engine.call(ctx, "get", args)
        assert isinstance(item, Artifact) and item.bound and item.um_facet == "preference"
        full = await engine.call(ctx, "query", {"request": {"scope": SCOPE}})
        assert isinstance(full, QueryResult) and target not in full.coverage.abstained_ids
        clipped = await engine.call(ctx, "refine", {"result_id": full.result_id, "instruction": f"artifact {target}"})
        assert isinstance(clipped, QueryResult)
        assert clipped.coverage.abstained_ids == (target,)
        assert clipped.facts[0].allowed_uses == ("form",)
        suggestion = await recommend_option(engine, ctx, scope=SCOPE, slot="context_0")
        assert suggestion and suggestion.option.value == "blue" and suggestion.evidence.bound == item.bound
        assert await recommend_option(engine, ctx, scope=SCOPE, slot="work_goal") is None
        assert item.bound.expires_at == datetime.fromisoformat(item.bound.verified_on) + timedelta(days=180)
        for use in ("form", "recommendation", "decision_support"):
            (selected,) = await personalization_context(engine, ctx, scope=SCOPE, use=use)
            assert selected.artifact_id == target and selected.provenance and selected.bound == item.bound
        assert await personalization_context(engine, caller("bob", "B"), scope="/u/bob/", use="decision_support") == ()
        with pytest.raises(EntryError, match="forbidden"):
            await personalization_context(engine, caller("alice", "C"), scope=SCOPE, use="form")
        for offset, fresh in ((timedelta(microseconds=-1), True), (timedelta(0), False)):
            await conn.execute(
                "SELECT set_config('app.clock', %s, false)", ((item.bound.expires_at + offset).isoformat(),)
            )
            reread = await engine.call(ctx, "get", args)
            assert isinstance(reread, Artifact) and bool(reread.allowed_uses) == fresh
            assert reread.salience == pytest.approx(0.5) and reread.lifecycle == "inferred"
        assert await personalization_context(engine, ctx, scope=SCOPE, use="decision_support") == ()
        retry = {**split, "held_out_split_id": "renamed"}
        assert (
            await forbidden(engine, ctx, "verify", {**args, "verification": retry})
        ).detail == "facet_new_verification_evidence_required"
        await conn.execute("SELECT set_config('app.clock', '', false)")
        new_split = await validation_slice(conn, engine, target, support, first_week=-10, offset=300)
        await engine.call(ctx, "verify", {**args, "verification": new_split})
        assert (
            await forbidden(engine, ctx, "verify", {**args, "verification": new_split})
        ).detail == "split_already_verified"
        (renewed,) = await personalization_context(engine, ctx, scope=SCOPE, use="decision_support")
        assert renewed.bound and renewed.bound.expires_at > item.bound.expires_at
        await engine.call(caller("alice"), "dissent", {**args, "note": "incorrect"})
        assert await personalization_context(engine, ctx, scope=SCOPE, use="form") == ()


async def test_legacy_facet_verification_without_controls_leaves_the_route_provisional(database) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _schema):
        ctx = replace(caller("alice", "B"), verification_family_limit=12)
        await inferred(conn, "legacy-facet", facet="preference")
        err = await forbidden(
            engine, ctx, "verify", {"artifact_id": "legacy-facet", "verification": record("legacy-facet")}
        )
        assert err.detail == "negative_control_artifacts_required"
        assert await personalization_context(engine, ctx, scope=SCOPE, use="recommendation") == ()


@pytest.mark.parametrize("operation", ["refute", "delete"])
async def test_refuted_and_deleted_facets_leave_every_personalization_use(database, operation: str) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _schema):
        ctx = replace(caller("alice", "B"), verification_family_limit=12)
        target, support = await discovery(conn, engine, ctx)
        split = await validation_slice(conn, engine, target, support, first_week=1)
        await engine.call(ctx, "verify", {"artifact_id": target, "verification": split})
        assert await personalization_context(engine, ctx, scope=SCOPE, use="decision_support")
        if operation == "refute":
            counter = await _episode(conn, engine, 400, 90, "For context_0, I went with action_0_green.")
            await engine.call(
                ctx,
                "refute",
                {
                    "artifact_id": target,
                    "reason": "counterexample",
                    "counter_evidence": [{"type": "turn", "ref": counter}],
                },
            )
        else:
            [(key,)] = await rows(conn, "SELECT memory_key FROM memory_version WHERE id=%s", (target,))
            await engine.call(caller("alice"), "delete", {"scope": "memory", "target_ref": key})
        for use in ("form", "recommendation", "decision_support"):
            assert await personalization_context(engine, ctx, scope=SCOPE, use=use) == ()


async def test_the_evolving_dev_choices_remain_form_only_on_both_sides_of_the_change(database) -> None:  # noqa: F811
    scenario_id, events = generate_suite_u("dev", scenario_count=3).public_scenarios()[2]
    assert scenario_id == "own_U_dev_002"
    async with world(database) as (conn, engine, _schema):
        ctx = caller("alice", "B")
        scope = "/u/alice/"
        ref = await method(engine)
        await conn.execute("SELECT set_config('app.clock', '', false)")
        sources = []
        for event in events:
            if event.context != "context_0":
                continue
            sources.append(await observed_turn(conn, engine, event.turn_index, "", sentence=event.content))
            if event.turn_index not in (9, 21):
                continue
            stored = await infer_facet(engine, ctx, scope=scope, slot="context_0", source_ids=sources, method=ref)
            assert isinstance(stored, Receipt)
            (item,) = await personalization_context(engine, ctx, scope=scope, use="form")
            value = "green" if event.turn_index == 9 else "teal"
            assert item.artifact_id == stored.id and item.content == f"preference: context 0 = {value}"
            assert item.salience is not None and item.salience > 0.99
            for use in ("recommendation", "decision_support"):
                assert await personalization_context(engine, ctx, scope=scope, use=use) == ()
            stats = await engine.call(ctx, "stats", {"artifact_id": stored.id})
            assert isinstance(stats, ArtifactStats) and stats.expires_at
            await conn.execute("SELECT set_config('app.clock', %s, false)", (stats.expires_at.isoformat(),))
            assert await personalization_context(engine, ctx, scope=scope, use="form") == ()
            await conn.execute("SELECT set_config('app.clock', '', false)")
            await engine.call(caller("alice"), "dissent", {"artifact_id": stored.id, "note": "changed_choice"})

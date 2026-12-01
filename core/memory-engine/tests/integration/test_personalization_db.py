"""Exercise facet routing, decay and renewal through the production composition."""

from datetime import datetime, timedelta

import pytest

from chronamind_cognition.facets import infer_facet
from chronamind_cognition.personalization import personalization_context, recommend_option
from custom_memory_engine.api.entry import EntryError
from custom_memory_engine.api.read_handlers import Artifact
from custom_memory_engine.api.runtime import DbTargets, Receipt
from custom_memory_engine.api.wiring import wire_engine
from custom_memory_engine.engine.statistics import ArtifactStats
from custom_memory_engine.worker.maintenance import default_maintenance_profile
from research.benchmarks.own_U.generator import generate_suite_u
from tests.integration.test_api_wiring_lifecycle_db import grounded, inferred, record, world
from tests.integration.test_api_wiring_structure import caller, database, forbidden  # noqa: F401
from tests.integration.test_facet_ledger_db import observed_turn
from tests.integration.test_infer_db import method

pytestmark = pytest.mark.integration


async def test_the_public_ladder_demotes_at_expiry_and_requires_new_ground_for_renewal(database) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _schema):
        ctx = caller("alice", "B")
        args = {"artifact_id": "facet"}
        await inferred(conn, "facet", facet="context", content="context: work context = planning")
        assert await recommend_option(engine, ctx, scope="/u/alice/", slot="work_context") is None
        item = await engine.call(ctx, "get", args)
        assert isinstance(item, Artifact) and item.allowed_uses == ("form",)
        assert await personalization_context(engine, ctx, scope="/u/alice/", use="recommendation") == ()
        ungrounded = record("facet", held_out_artifact_ids=["facet"])
        refusal = await forbidden(engine, ctx, "verify", {**args, "verification": ungrounded})
        assert refusal.detail == "facet_grounded_evidence_required"
        await engine.call(ctx, "verify", {**args, "verification": record("facet")})
        item = await engine.call(ctx, "get", args)
        assert isinstance(item, Artifact) and item.bound and item.um_facet == "context"
        suggestion = await recommend_option(engine, ctx, scope="/u/alice/", slot="work_context")
        assert suggestion and suggestion.option.value == "planning" and suggestion.evidence.bound == item.bound
        assert await recommend_option(engine, ctx, scope="/u/alice/", slot="work_goal") is None
        start = datetime.fromisoformat(item.bound.verified_on)
        assert item.bound.expires_at == start + timedelta(days=14)
        for use in ("form", "recommendation", "decision_support"):
            (selected,) = await personalization_context(engine, ctx, scope="/u/alice/", use=use)
            assert selected.artifact_id == "facet" and selected.provenance and selected.bound == item.bound
        assert await personalization_context(engine, caller("bob", "B"), scope="/u/bob/", use="decision_support") == ()
        with pytest.raises(EntryError, match="forbidden"):
            await personalization_context(engine, caller("alice", "C"), scope="/u/alice/", use="form")
        for offset, fresh in ((timedelta(microseconds=-1), True), (timedelta(0), False)):
            await conn.execute(
                "SELECT set_config('app.clock', %s, false)", ((item.bound.expires_at + offset).isoformat(),)
            )
            reread = await engine.call(ctx, "get", args)
            assert isinstance(reread, Artifact) and bool(reread.allowed_uses) == fresh
            assert reread.salience == pytest.approx(0.5)
            assert reread.lifecycle == "inferred"
        assert await personalization_context(engine, ctx, scope="/u/alice/", use="decision_support") == ()
        retry = record("facet", held_out_split_id="another-split")
        refusal = await forbidden(engine, ctx, "verify", {**args, "verification": retry})
        assert refusal.detail == "facet_new_verification_evidence_required"
        await conn.execute("SELECT set_config('app.clock', '', false)")
        await grounded(conn, "new-ground")
        retry["held_out_artifact_ids"] = ["new-ground"]
        await engine.call(ctx, "verify", {**args, "verification": retry})
        assert (
            await forbidden(engine, ctx, "verify", {**args, "verification": retry})
        ).detail == "split_already_verified"
        (renewed,) = await personalization_context(engine, ctx, scope="/u/alice/", use="decision_support")
        assert renewed.bound and renewed.bound.expires_at > item.bound.expires_at
        await engine.call(caller("alice"), "dissent", {**args, "note": "incorrect"})
        assert await personalization_context(engine, ctx, scope="/u/alice/", use="form") == ()


async def test_the_configured_facet_window_controls_the_verified_bound(database) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _schema):
        assert isinstance(engine.resolver, DbTargets)
        profile = default_maintenance_profile()
        profile.abstraction_expiry.days_by_facet["goal"] = 7
        engine = wire_engine(engine.resolver.runtime, profile=profile)
        ctx = caller("alice", "B")
        await inferred(conn, "goal", facet="goal")
        await engine.call(ctx, "verify", {"artifact_id": "goal", "verification": record("goal")})
        result = await engine.call(ctx, "get", {"artifact_id": "goal"})
        assert isinstance(result, Artifact) and result.bound
        assert result.bound.expires_at - datetime.fromisoformat(result.bound.verified_on) == timedelta(days=7)


@pytest.mark.parametrize("operation", ["refute", "delete"])
async def test_refuted_and_deleted_facets_leave_every_personalization_use(database, operation: str) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _schema):
        ctx = caller("alice", "B")
        await inferred(conn, "retire-me", facet="preference")
        await engine.call(ctx, "verify", {"artifact_id": "retire-me", "verification": record("retire-me")})
        assert await personalization_context(engine, ctx, scope="/u/alice/", use="decision_support")
        if operation == "refute":
            await grounded(conn, "counter")
            await engine.call(
                ctx,
                "refute",
                {
                    "artifact_id": "retire-me",
                    "reason": "counterexample",
                    "counter_evidence": [{"type": "turn", "ref": "counter"}],
                },
            )
        else:
            await engine.call(caller("alice"), "delete", {"scope": "memory", "target_ref": "retire-me"})
        for use in ("form", "recommendation", "decision_support"):
            assert await personalization_context(engine, ctx, scope="/u/alice/", use=use) == ()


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

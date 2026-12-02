"""Run the blind paired development harness against disposable PostgreSQL."""

from dataclasses import replace
from datetime import timedelta

import pytest

from chronamind_cognition.candidates import Predicate, Score
from custom_memory_engine.api.artifacts import ArtifactStats, canonical_hash
from custom_memory_engine.api.entry import EntryError
from custom_memory_engine.api.read_handlers import Artifact, QueryResult
from custom_memory_engine.api.runtime import DbTargets, Receipt
from custom_memory_engine.api.wiring import wire_engine
from evaluation.pilot.w5_public_runtime import Followup, SyntheticScenario, run_g5_trace
from tests.integration.test_api_wiring_lifecycle_db import grounded, inferred, world
from tests.integration.test_api_wiring_structure import T0, caller, database  # noqa: F401
from tests.integration.test_read_path_db import CODING_PROFILE, episode

pytestmark = pytest.mark.integration
START = T0 - timedelta(weeks=100)
DISCOVERY = "For context_0, I went with action_0_blue."
CONTROL = "For context_1, I went with action_1_green."


class Model:
    def __init__(self):
        self.calls = []

    async def predict(self, passages):
        self.calls.append(("predict", passages))
        text = passages[0].rstrip(".")
        if text.startswith("For "):
            context, outcome = text.removeprefix("For ").split(", I went with ")
        else:
            context, outcome = text.removeprefix("When ").split(", ")
        return Predicate(context=context, outcome=outcome)

    async def propose(self, passages):
        return await self.predict(passages)

    async def score(self, predicate, passage):
        self.calls.append(("score", passage))
        return Score(
            state="support"
            if passage == f"For {predicate.context}, I went with {predicate.outcome}."
            else predicate.observation(passage) or "undetermined",
            quote=passage,
        )


async def observe(conn, engine, user, index, week, text):
    when = START + timedelta(weeks=week)
    key = f"{user}-{index}"
    await conn.execute("INSERT INTO session (id,user_id,started_at) VALUES (%s,%s,%s)", (key, user, when))
    await conn.execute(
        "INSERT INTO turn (id,session_id,user_id,sequence_no,role,content,occurred_at) "
        "VALUES (%s,%s,%s,1,'user',%s,%s)",
        (key, key, user, text, when),
    )
    result = await engine.call(
        caller(user),
        "ingest_episode",
        dict(
            scope=f"/u/{user}/",
            source=dict(type="turn", ref=key, span=text, content_hash=canonical_hash(text)),
            content=text,
            event_time=when.isoformat(),
            idempotency_key=key,
        ),
    )
    assert isinstance(result, Receipt)
    return result.id


async def replay(engine, scenario, p, x, **kwargs):
    return await run_g5_trace(
        engine,
        caller("alice", "B"),
        [scenario],
        freeform_ctx=caller("bob", "B"),
        provider=p,
        blind_provider=x,
        **kwargs,
    )


@pytest.mark.parametrize(
    ("case", "relation"),
    [
        ("matched_controls", False),
        ("biased_controls", False),
        ("inconclusive", False),
        ("null", False),
        ("matched_controls", True),
        ("biased_controls", True),
    ],
)
async def test_paired_discovery_and_public_verdict(database, case, relation):  # noqa: F811
    async with world(database) as (conn, engine, _):
        assert isinstance(engine.resolver, DbTargets)
        engine = wire_engine(
            engine.resolver.runtime, profile=CODING_PROFILE.model_copy(update={"facets": ("preference",)})
        )
        p, x = Model(), Model()
        follow = None
        discovery = "When planning, I take notes." if relation else DISCOVERY
        if relation:
            control = (
                "When drafting, it is false that I take notes."
                if case == "matched_controls"
                else "When drafting, I take notes."
            )
        else:
            control = CONTROL if case == "matched_controls" else "For context_1, I went with action_1_blue."
        sources = {}
        for user in ("alice", "bob"):
            sources[user] = tuple(
                [await observe(conn, engine, user, i, 0, discovery) for i in range(72 if case != "null" else 0)]
            )
            if case in ("matched_controls", "biased_controls"):
                held = tuple([await observe(conn, engine, user, 100 + i, i + 1, discovery) for i in range(80)])
                controls = tuple(
                    [
                        await observe(
                            conn,
                            engine,
                            user,
                            200 + i,
                            i + 81,
                            control,
                        )
                        for i in range(8)
                    ]
                )
                if user == "alice":
                    follow = Followup(START + timedelta(weeks=1), START + timedelta(weeks=89), held, controls)
        await conn.execute("SELECT set_config('app.clock', '', false)")
        scenario = SyntheticScenario(case, START, START + timedelta(days=1), follow)
        trace = await replay(engine, scenario, p, x)
        proposed = [e for e in trace.events if e.arm == "P"]
        (free,) = [e for e in trace.events if e.arm == "X-freeform"]
        if case == "null":
            assert [e.outcome for e in trace.events] == ["null", "null"]
            assert trace.outputs_by_arm == trace.attempts_by_arm == {"P": 0, "X-freeform": 0}
            return
        expected = {"matched_controls": "verified", "biased_controls": "rejected"}.get(case, case)
        assert proposed[-1].outcome == expected, [(e.outcome, e.detail) for e in proposed]
        assert [e.outcome for e in proposed[:-1]] == ["proposal", "inferred"]
        assert free.outcome == "proposal" and free.prediction == proposed[0].prediction
        if follow:
            assert proposed[-1].detail == (
                "verification_majority_baseline_unmet" if case == "biased_controls" else None
            )
            independent = set(proposed[1].provenance)
            assert len(independent) == 40
            assert independent == set(sources["alice"]) - set(proposed[0].provenance)
            assert independent.isdisjoint(follow.held_out + follow.controls)
            assert proposed[-1].followup == follow
        assert x.calls == [p.calls[0]] and x.calls[0][1] == (discovery,) * len(free.provenance)
        for ids, user in ((free.provenance, "bob"), (proposed[0].provenance, "alice")):
            assert len(set(ids)) == len(ids) == 32
            assert set(ids) < set(sources[user])
        assert [op for user, op in trace.public_calls if user == "bob"] == ["query"]
        assert [op for user, op in trace.public_calls if user == "alice"].count("infer") == 1
        assert ("alice", "verify") in trace.public_calls if follow else ("alice", "verify") not in trace.public_calls
        assert trace.outputs_by_arm == {"P": 1, "X-freeform": 1}
        assert trace.attempts_by_arm == {"P": 34, "X-freeform": 1}
        assert len(p.calls) == 33
        stats = await engine.call(caller("alice", "B"), "stats", {"artifact_id": proposed[-1].artifact_id})
        assert isinstance(stats, ArtifactStats)
        assert stats.verification == ("verified" if expected == "verified" else "unverified")
        if follow:
            assert stats.support_count == stats.opportunity_count == 40
        if expected == "verified":
            assert set(stats.verified_support_ids) == set(proposed[1].provenance)
            assert follow is not None
            contaminated = replace(follow, controls=(proposed[1].provenance[0],))
            with pytest.raises(ValueError, match="overlapping_inference_and_followup"):
                await replay(engine, replace(scenario, followup=contaminated), Model(), Model())
            if relation:
                ctx = caller("alice", "B")
                target = {"artifact_id": proposed[-1].artifact_id}
                assert stats.verified_on is not None and stats.expires_at is not None
                assert stats.expires_at == stats.verified_on + timedelta(days=14)
                current = await engine.call(ctx, "get", target)
                assert isinstance(current, Artifact) and current.channel == "facts" and current.bound
                assert current.bound.expires_at == stats.expires_at
                request = {"request": {"scope": ctx.write_scope, "limit": 256}}
                page = await engine.call(ctx, "query", request)
                assert isinstance(page, QueryResult)
                assert any(row.artifact_id == current.artifact_id and row.bound == current.bound for row in page.facts)
                await conn.execute("SELECT set_config('app.clock', %s, false)", (stats.expires_at.isoformat(),))
                expired = await engine.call(ctx, "get", target)
                assert isinstance(expired, Artifact) and expired.channel == "hypotheses"
                page = await engine.call(ctx, "query", request)
                assert isinstance(page, QueryResult) and current.artifact_id not in {
                    row.artifact_id for row in page.facts
                }
                await conn.execute("SELECT set_config('app.clock', '', false)")
                with pytest.raises(EntryError) as refused:
                    await engine.call(
                        replace(ctx, verification_family_limit=1),
                        "verify",
                        {
                            **target,
                            "verification": {
                                "outcome": "verified",
                                "held_out_split_id": "renamed-split",
                                "negative_control_slice_id": "controls",
                                "support_context_key": "inference",
                                "held_out_context_key": "followup",
                                "support_window": (START, follow.start),
                                "held_out_window": (follow.start, follow.end),
                                "support_artifact_ids": proposed[1].provenance,
                                "held_out_artifact_ids": follow.held_out,
                                "negative_control_artifact_ids": follow.controls,
                            },
                        },
                    )
                assert refused.value.detail == "relation_new_verification_evidence_required"
                source = proposed[1].provenance[-1]
                cursor = await conn.execute("SELECT memory_key FROM memory_version WHERE id = %s", (source,))
                source_row = await cursor.fetchone()
                assert source_row is not None
                await engine.call(caller("alice"), "delete", {"scope": "memory", "target_ref": source_row[0]})
                with pytest.raises(EntryError, match="forbidden"):
                    await engine.call(ctx, "get", target)


@pytest.mark.parametrize("failure", ["embed", "propose", "score"])
async def test_primary_failure_retains_attempts_and_public_trace(database, failure):  # noqa: F811
    class Primary(Model):
        async def embed(self, texts):
            if failure == "embed":
                raise ConnectionError("offline")
            return [(1.0, 0.0)] * len(texts)

        async def propose(self, passages):
            if failure == "propose":
                raise ConnectionError("offline")
            return await super().propose(passages)

        async def score(self, predicate, passage):
            raise ConnectionError("offline")

    async with world(database) as (conn, engine, _):
        scenario = SyntheticScenario("primary-failure", START, START + timedelta(days=1))
        for user in ("alice", "bob"):
            for i in range(2):
                await observe(conn, engine, user, i, 0, "When reviewing, I take notes.")
        await conn.execute("SELECT set_config('app.clock', '', false)")
        primary = Primary()
        trace = await replay(engine, scenario, primary, Model(), embedder=primary)
        (event,) = [e for e in trace.events if e.arm == "P"]
        attempts = ("embed", "propose", "score")
        assert event.attempts == attempts[: attempts.index(failure) + 1]
        assert trace.attempts_by_arm["P"] == len(event.attempts)
        assert event.outcome == "inconclusive" and event.outputs == 0
        assert ("alice", "infer") not in trace.public_calls


async def test_blind_prediction_failure_and_mismatched_exposure(database):  # noqa: F811
    class Offline:
        async def predict(self, passages):
            raise ConnectionError

    async with world(database) as (conn, engine, _):
        scenario = SyntheticScenario("relation", START, START + timedelta(days=1))
        for user in ("alice", "bob"):
            for i in range(2):
                await observe(conn, engine, user, i, 0, "When reviewing, I take notes.")
        await conn.execute("SELECT set_config('app.clock', '', false)")
        trace = await replay(engine, scenario, Model(), Offline())
        (free,) = [e for e in trace.events if e.arm == "X-freeform"]
        assert (free.outcome, free.physical_attempts, free.outputs) == ("inconclusive", 1, 0)
        assert [e.outcome for e in trace.events if e.arm == "P"] == ["proposal", "inferred", "inconclusive"]
        await observe(conn, engine, "bob", 3, 0, "A different observation.")
        with pytest.raises(ValueError, match="unmatched_discovery_exposure"):
            await replay(engine, scenario, Model(), Offline())


@pytest.mark.parametrize("groups", [2, 3, 4])
async def test_multiple_recall_groups_preserve_pairs_and_enforce_slot_limit(database, groups):  # noqa: F811
    class GroupEmbedding:
        async def embed(self, texts):
            return [tuple(float(f"group {i}," in text) for i in range(groups + 1)) for text in texts]

    class GroupModel(Model):
        async def score(self, predicate, passage):
            self.calls.append(("score", passage))
            return Score(state=predicate.observation(passage) or "outside_context", quote=passage)

        async def predict(self, passages):
            self.calls.append(("predict", passages))
            index = groups if len(passages) > 2 else int(passages[0].split(",")[0].split()[-1])
            return Predicate(context=f"group {index}", outcome="I take notes")

    async with world(database) as (conn, engine, _):
        scenario = SyntheticScenario("grouped", START, START + timedelta(days=1))
        texts = {}
        for user in ("alice", "bob"):
            texts[user] = {}
            for i in range(2 * groups + 1):
                passage = f"When group {i // 2}, I take notes."
                artifact_id = await observe(conn, engine, user, i, 0, passage)
                texts[user][artifact_id] = passage
        await conn.execute("SELECT set_config('app.clock', '', false)")
        p, x = GroupModel(), GroupModel()
        if groups == 4:
            with pytest.raises(ValueError, match="proposal_slot_overflow"):
                await replay(engine, scenario, p, x, embedder=GroupEmbedding())
            assert all(op != "score" for op, _ in p.calls)
            return
        trace = await replay(engine, scenario, p, x, embedder=GroupEmbedding())
        family = groups + 1
        assert trace.outputs_by_arm == {"P": family, "X-freeform": family}
        assert trace.attempts_by_arm == {"P": 1 + family + family * (2 * groups + 1), "X-freeform": family}
        assert [call for call in p.calls if call[0] == "predict"] == x.calls
        assert x.calls[-1][1] == tuple(texts["alice"][i] for i in sorted(texts["alice"]))
        free = [e for e in trace.events if e.arm == "X-freeform"]
        assert [tuple(texts["bob"][i] for i in event.provenance) for event in free] == [p for _, p in x.calls]
        inferred = {e.prediction: e.artifact_id for e in trace.events if e.outcome == "inferred"}
        assert len(inferred) == len(set(inferred.values())) == groups
        assert [e.detail for e in trace.events if e.outcome == "rejected"] == ["relation_source_mismatch"]
        replayed = await replay(engine, scenario, GroupModel(), GroupModel(), embedder=GroupEmbedding())
        assert {e.prediction: e.artifact_id for e in replayed.events if e.outcome == "inferred"} == inferred

        class Repeated(GroupModel):
            async def predict(self, passages):
                return Predicate(context="group 0", outcome="I take notes")

        repeated = await replay(engine, scenario, Repeated(), Repeated(), embedder=GroupEmbedding())
        assert repeated.outputs_by_arm == {"P": 1, "X-freeform": 1}
        for arm in ("P", "X-freeform"):
            assert sum(e.outcome == "duplicate" for e in repeated.events if e.arm == arm) == groups

        class RecordingEngine:
            def __init__(self):
                self.limits = []

            async def call(self, ctx, operation, arguments):
                if operation == "verify":
                    self.limits.append(ctx.verification_family_limit)
                return await engine.call(ctx, operation, arguments)

        for i in range(2 * groups):
            await observe(conn, engine, "alice", 100 + i, 1, f"When group {i // 2}, I take notes.")
        held = await observe(conn, engine, "alice", 200, 2, "When group 0, I take notes.")
        control = await observe(conn, engine, "alice", 201, 3, "When group 1, I skip notes.")
        follow = Followup(START + timedelta(weeks=2), START + timedelta(weeks=4), (held,), (control,))
        recording = RecordingEngine()
        trace = await replay(
            recording, replace(scenario, followup=follow), GroupModel(), GroupModel(), embedder=GroupEmbedding()
        )
        # The last proposal has no independent witnesses. It still belongs to the same look.
        assert recording.limits == [family] * groups
        assert sum(e.detail == "admission_bound_unmet" for e in trace.events) == groups


async def test_development_refutation_records_public_retirement(database):  # noqa: F811
    async with world(database) as (conn, engine, _):
        await inferred(conn, "g5-prior")
        await grounded(conn, "g5-successor", content="A later supported revision")
        await engine.call(caller("alice"), "link", {"from": "g5-successor", "to": "g5-prior", "type": "refines"})
        counter = await engine.call(
            caller("alice", "B"), "ingest_episode", episode("/u/alice/", "g5-counter", "Afternoons work on Tuesdays")
        )
        assert isinstance(counter, Receipt)
        scenario = SyntheticScenario(
            "retire",
            START,
            START + timedelta(days=1),
            target_id="g5-prior",
            counter_evidence=({"type": "tool", "ref": counter.id},),
        )
        trace = await replay(engine, scenario, Model(), Model())
        assert (trace.events[-1].outcome, trace.events[-1].artifact_id, trace.events[-1].detail) == (
            "refuted",
            "g5-prior",
            "retired",
        )


async def test_rejects_shared_tenant_and_non_development_execution():
    class UnusedEngine:
        async def call(self, ctx, operation, arguments):
            pytest.fail("unexpected engine call")

    ctx = caller("alice", "B")
    for flag, reason in ((True, "separate_tier_b_tenants"), (False, "development_only")):
        with pytest.raises(ValueError, match=reason):
            await run_g5_trace(
                UnusedEngine(),
                ctx,
                [],
                freeform_ctx=ctx,
                provider=Model(),
                blind_provider=Model(),
                development_only=flag,
            )

"""Run the blind paired development harness against disposable PostgreSQL."""

from datetime import timedelta

import pytest

from chronamind_cognition.candidates import Predicate, Score
from custom_memory_engine.api.runtime import DbTargets, Receipt
from custom_memory_engine.api.wiring import wire_engine
from custom_memory_engine.engine.statistics import ArtifactStats
from custom_memory_engine.grounding.sources import canonical_hash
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


async def replay(engine, scenario, p, x):
    return await run_g5_trace(
        engine, caller("alice", "B"), [scenario], freeform_ctx=caller("bob", "B"), provider=p, blind_provider=x
    )


@pytest.mark.parametrize("case", ["verified", "rejected", "inconclusive", "null"])
async def test_paired_discovery_and_public_verdict(database, case):  # noqa: F811
    async with world(database) as (conn, engine, _):
        assert isinstance(engine.resolver, DbTargets)
        engine = wire_engine(
            engine.resolver.runtime, profile=CODING_PROFILE.model_copy(update={"facets": ("preference",)})
        )
        p, x = Model(), Model()
        follow = None
        sources = {}
        for user in ("alice", "bob"):
            sources[user] = tuple(
                [await observe(conn, engine, user, i, 0, DISCOVERY) for i in range(40 if case != "null" else 0)]
            )
            if case in ("verified", "rejected"):
                held = tuple([await observe(conn, engine, user, 100 + i, i + 1, DISCOVERY) for i in range(80)])
                controls = tuple(
                    [
                        await observe(
                            conn,
                            engine,
                            user,
                            200 + i,
                            i + 81,
                            CONTROL if case == "verified" else "For context_1, I went with action_1_blue.",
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
        assert proposed[-1].outcome == case, [(e.outcome, e.detail) for e in proposed]
        assert [e.outcome for e in proposed[:-1]] == ["proposal", "inferred"]
        assert free.outcome == "proposal" and free.prediction == proposed[0].prediction
        if case == "rejected":
            assert proposed[-1].detail == "verification_majority_baseline_unmet"
        assert x.calls == [p.calls[0]] and x.calls[0][1] == (DISCOVERY,) * len(free.provenance)
        assert set(free.provenance) == set(sources["bob"]) and set(proposed[0].provenance) == set(sources["alice"])
        assert [op for user, op in trace.public_calls if user == "bob"] == ["query"]
        assert [op for user, op in trace.public_calls if user == "alice"].count("infer") == 1
        assert ("alice", "verify") in trace.public_calls if follow else ("alice", "verify") not in trace.public_calls
        assert trace.outputs_by_arm == {"P": 1, "X-freeform": 1}
        assert trace.attempts_by_arm == {"P": 1 + len(p.calls), "X-freeform": 1}
        stats = await engine.call(caller("alice", "B"), "stats", {"artifact_id": proposed[-1].artifact_id})
        assert isinstance(stats, ArtifactStats)
        if case == "verified":
            assert follow is not None
            assert stats.verification == "verified" and stats.windows_disjoint and stats.refutation_attempts >= 3
            assert set(stats.verified_held_out_ids) == set(follow.held_out)
            assert set(stats.verified_negative_control_ids) == set(follow.controls)
        else:
            assert stats.verification == "unverified"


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

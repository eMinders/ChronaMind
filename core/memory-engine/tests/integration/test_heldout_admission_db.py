"""Exercise typed verification against actual derivations, turn witnesses and calendar weeks."""

from datetime import timedelta

import pytest
from psycopg import AsyncConnection

from chronamind_cognition.facets import infer_facet
from chronamind_cognition.pipeline import VerificationSplit, Verify, run_reflection_pipeline
from chronamind_cognition.scheduler import CompletedBlock, ReflectionLimits, ReflectionQueue
from custom_memory_engine.api.entry import Engine
from custom_memory_engine.api.read_handlers import Artifact
from custom_memory_engine.api.relation_predicate import RelationPredicate
from custom_memory_engine.api.runtime import DbTargets, Receipt
from custom_memory_engine.api.wiring import wire_engine
from custom_memory_engine.engine.heldout_admission import evaluate_heldout
from custom_memory_engine.engine.statistics import ArtifactStats
from custom_memory_engine.engine.transactions import CandidateVersionInput, DerivationInput, commit_initial_version
from custom_memory_engine.engine.verification import SplitWindow, VerificationError
from custom_memory_engine.grounding.sources import canonical_hash
from custom_memory_engine.soundness.admission import TAIL_PROBABILITY, cp_upper
from custom_memory_engine.soundness.blocks import block_history, week_fingerprint
from tests.integration.test_api_wiring_structure import T0, caller, database, world  # noqa: F401
from tests.integration.test_infer_db import method
from tests.integration.test_read_path_db import CODING_PROFILE

pytestmark = pytest.mark.integration
BLUE = "For context_0, I went with action_0_blue."
OTHER = "For context_1, I went with action_1_green."
START = T0 - timedelta(weeks=100)


async def _episode(conn: AsyncConnection, engine: Engine, index: int, week: int, text: str) -> str:
    when = START + timedelta(weeks=week)
    await conn.execute(
        "INSERT INTO session (id,user_id,started_at) VALUES (%s,'alice',%s)", (f"session-{index}", when)
    )
    await conn.execute(
        "INSERT INTO turn (id,session_id,user_id,sequence_no,role,content,occurred_at) "
        "VALUES (%s,%s,'alice',1,'user',%s,%s)",
        (f"turn-{index}", f"session-{index}", text, when),
    )
    receipt = await engine.call(
        caller("alice"),
        "ingest_episode",
        dict(
            scope="/u/alice/",
            source=dict(type="turn", ref=f"turn-{index}", span=text, content_hash=canonical_hash(text)),
            content=text,
            event_time=when.isoformat(),
            idempotency_key=f"obs-{index}",
        ),
    )
    assert isinstance(receipt, Receipt)
    return receipt.id


@pytest.mark.parametrize(
    ("relation", "scenario"),
    [
        (False, "admit"),
        (True, "admit"),
        (False, "majority"),
        (True, "majority"),
        (False, "incomparable"),
        (True, "one_control_block"),
    ],
)
async def test_only_disjoint_complete_grounded_weeks_admit_the_typed_claim(
    database,  # noqa: F811
    relation: bool,
    scenario: str,
) -> None:
    async with world(database) as (conn, initial, schema):
        assert isinstance(initial.resolver, DbTargets)
        runtime = initial.resolver.runtime
        engine = wire_engine(runtime, profile=CODING_PROFILE.model_copy(update={"facets": ("preference",)}))
        ref = await method(engine)
        statement = "When planning, I use bullets." if relation else BLUE
        control_text = "When drafting, it is false that I use bullets." if relation else OTHER
        if scenario == "majority":
            control_text = "When drafting, I use bullets." if relation else "For context_1, I went with action_1_blue."
        if scenario == "incomparable":
            control_text = "I chose bullets for feedback."
        support = tuple([await _episode(conn, engine, i, 0, statement) for i in range(2)])
        await conn.execute("SELECT set_config('app.clock', '', false)")
        ctx = caller("alice", "B")

        async def store_relation(identifier: str) -> None:
            pred = RelationPredicate(context="planning", outcome="I use bullets")
            async with runtime.session("alice") as connection:
                await commit_initial_version(
                    connection,
                    CandidateVersionInput(
                        version_id=identifier,
                        memory_key=identifier,
                        user_id="alice",
                        scope_path="/u/alice/",
                        method_id=ref["id"],
                        subject_key="self",
                        predicate_key="statement",
                        semantic_slot="recurring_relation",
                        single_valued=False,
                        content=pred.statement,
                        valid_from=T0,
                        layer="persona",
                        confidence=None,
                        derivations=tuple(
                            DerivationInput(source_version_id=s, derivation_type="consolidation") for s in support
                        ),
                    ),
                    schema_name=schema,
                )

        if relation:
            target_id = "typed-relation"
            await store_relation(target_id)
        else:
            target = await infer_facet(
                engine, ctx, scope="/u/alice/", slot="context_0", source_ids=support, method=ref
            )
            assert isinstance(target, Receipt)
            target_id = target.id
        # One week has two observations. It contributes one trial even with distinct sessions.
        held = tuple([await _episode(conn, engine, 2 + i, 1 + min(i, 79), statement) for i in range(81)])
        controls = tuple(
            [
                await _episode(conn, engine, 100 + i, 81 if scenario == "one_control_block" else 81 + i, control_text)
                for i in range(8)
            ]
        )

        async def evaluate(
            *,
            support_ids: tuple[str, ...] = support,
            held_out_ids: tuple[str, ...] = held,
            control_ids: tuple[str, ...] = controls,
            family_size_bound: int = 1,
            expected_blocks: tuple[int, int] | None = None,
            expected_block_history: str | None = None,
        ) -> float:
            async with runtime.session("alice") as connection:
                return await evaluate_heldout(
                    connection,
                    user_id="alice",
                    artifact_id=target_id,
                    support_ids=support_ids,
                    held_out_ids=held_out_ids,
                    control_ids=control_ids,
                    support_window=SplitWindow(START, START + timedelta(weeks=1)),
                    held_out_window=SplitWindow(START + timedelta(weeks=1), START + timedelta(weeks=89)),
                    read_set=ctx.read_set,
                    schema_name=schema,
                    family_size_bound=family_size_bound,
                    expected_blocks=expected_blocks,
                    expected_block_history=expected_block_history,
                )

        if scenario != "admit":
            reason = {
                "one_control_block": "block_null_unmet",
                "incomparable": "control_invalid",
                "majority": "majority_baseline_unmet",
            }[scenario]
            with pytest.raises(VerificationError, match=reason):
                await evaluate(expected_blocks=(80, 0))
            return
        assert await evaluate(expected_blocks=(80, 0)) == pytest.approx(1 - cp_upper(0, 80))
        for invalid in (0, -1, True):
            with pytest.raises(VerificationError, match="family_bound_invalid"):
                await evaluate(family_size_bound=invalid)
        # Eight favorable, independently swappable weeks. 1/256 clears .05/12 but exceeds .05/13.
        assert await evaluate(family_size_bound=12) == pytest.approx(1 - cp_upper(0, 80, tail_probability=0.05 / 12))
        with pytest.raises(VerificationError, match="block_null_unmet"):
            await evaluate(family_size_bound=13)
        with pytest.raises(VerificationError, match="slice_incomplete"):
            await evaluate(held_out_ids=held[1:])
        with pytest.raises(VerificationError, match="support_mismatch"):
            await evaluate(support_ids=support[:1])
        with pytest.raises(VerificationError, match="block_count_mismatch"):
            await evaluate(expected_blocks=(81, 0))
        with pytest.raises(VerificationError, match="control_invalid"):
            await evaluate(held_out_ids=held[1:] + controls, control_ids=(held[0],))
        await conn.execute("UPDATE turn SET session_id='session-0',sequence_no=2 WHERE id='turn-2'")
        with pytest.raises(VerificationError, match="witness_invalid"):
            await evaluate()
        await conn.execute("UPDATE turn SET session_id='session-2' WHERE id='turn-2'")
        await conn.execute("UPDATE turn SET occurred_at=%s WHERE id='turn-2'", (START,))
        with pytest.raises(VerificationError, match="outside_window"):
            await evaluate()
        await conn.execute("UPDATE turn SET occurred_at=%s WHERE id='turn-2'", (START + timedelta(weeks=1),))
        await conn.execute("UPDATE turn SET role='assistant' WHERE id='turn-2'")
        with pytest.raises(VerificationError, match="witness_invalid"):
            await evaluate()
        await conn.execute("UPDATE turn SET role='user', content='unclear' WHERE id='turn-2'")
        with pytest.raises(VerificationError, match="witness_mismatch"):
            await evaluate()
        await conn.execute("UPDATE turn SET content=%s WHERE id='turn-2'", (statement,))
        unknown = await _episode(conn, engine, 91, 1, "unclear")
        assert await evaluate(held_out_ids=(*held, unknown), expected_blocks=(80, 1)) == pytest.approx(
            1 - cp_upper(1, 80)
        )
        # Keep all version IDs and totals, but move the failure from the first week to the second.
        groups = [(held[0], unknown), *((pin,) for pin in held[1:79]), held[79:]]
        swapped = block_history(
            (week_fingerprint((START + timedelta(weeks=i)).isocalendar()[:2], pins), i == 2)
            for i, pins in enumerate(groups, 1)
        )
        with pytest.raises(VerificationError, match="block_history_mismatch"):
            await evaluate(held_out_ids=(*held, unknown), expected_blocks=(80, 1), expected_block_history=swapped)
        with pytest.raises(VerificationError, match="control_invalid"):
            await evaluate(control_ids=(*controls, unknown))
        await conn.execute(
            "UPDATE turn SET occurred_at=%s WHERE id=ANY(%s)",
            (START + timedelta(weeks=1), [f"turn-{i}" for i in range(2, 83)]),
        )
        with pytest.raises(VerificationError, match="admission_bound_unmet"):
            await evaluate(held_out_ids=(*held, unknown), expected_blocks=(1, 1))


async def test_scheduled_verification_binds_the_entire_held_out_history(database) -> None:  # noqa: F811
    async with world(database) as (conn, initial, _):
        assert isinstance(initial.resolver, DbTargets)
        engine = wire_engine(
            initial.resolver.runtime, profile=CODING_PROFILE.model_copy(update={"facets": ("preference",)})
        )
        ctx = caller("alice", "B")
        ref = await method(engine)
        start = START - timedelta(weeks=50)
        support = tuple([await _episode(conn, engine, i, -50, BLUE) for i in range(40)])
        await conn.execute("SELECT set_config('app.clock', '', false)")
        target = await infer_facet(engine, ctx, scope="/u/alice/", slot="context_0", source_ids=support, method=ref)
        assert isinstance(target, Receipt)
        stats = await engine.call(ctx, "stats", {"artifact_id": target.id})
        assert isinstance(stats, ArtifactStats) and stats.method_family and stats.predicate_key
        n = 128
        held = tuple([await _episode(conn, engine, 100 + i, -49 + i, BLUE) for i in range(n)])
        controls = tuple([await _episode(conn, engine, 300 + i, 79 + i, OTHER) for i in range(8)])
        blocks = tuple(
            CompletedBlock(week_fingerprint((start + timedelta(weeks=i)).isocalendar()[:2], [pin]), False)
            for i, pin in enumerate(held, 1)
        )
        work = Verify(
            operation="verification",
            anchor=target.id,
            method_family=stats.method_family,
            predicate_key=stats.predicate_key,
            blocks=blocks,
            split=VerificationSplit(
                held_out_split_id="development",
                negative_control_slice_id="controls",
                support_window=(start, start + timedelta(weeks=1)),
                held_out_window=(start + timedelta(weeks=1), start + timedelta(weeks=n + 9)),
                support_context_key="discovery",
                held_out_context_key="followup",
                support_artifact_ids=support,
                held_out_artifact_ids=held,
                negative_control_artifact_ids=controls,
            ),
        )
        limits = ReflectionLimits(4, 1, 30, 1, n, 1, 32)
        dsn = database[0].database_url.get_secret_value()
        wrong_queue = ReflectionQueue(dsn, limits, queue_name="heldout-wrong")
        wrong = (CompletedBlock(week_fingerprint(start.isocalendar()[:2], held[:1]), False), *blocks[1:])
        for history in (wrong[:1], wrong):
            result = await run_reflection_pipeline(
                engine, ctx, work.model_copy(update={"blocks": history}), queue=wrong_queue, clock=lambda: 0
            )
            assert result.state == "suppressed"
        before = await engine.call(ctx, "get", {"artifact_id": target.id})
        assert isinstance(before, Artifact) and before.channel == "hypotheses"
        queue = ReflectionQueue(dsn, limits, queue_name="heldout-correct")
        result = await run_reflection_pipeline(engine, ctx, work, queue=queue, clock=lambda: 0)
        assert result.state == "completed"
        after = await engine.call(ctx, "get", {"artifact_id": target.id})
        assert isinstance(after, Artifact) and after.channel == "facts"
        stats = await engine.call(ctx, "stats", {"artifact_id": target.id})
        assert isinstance(stats, ArtifactStats) and stats.verification == "verified"
        assert stats.confidence == pytest.approx(1 - cp_upper(0, n, tail_probability=TAIL_PROBABILITY / (n * (n + 1))))
        pins = await conn.execute(
            "SELECT a.role, a.artifact_id FROM verification_artifact a "
            "JOIN verification v ON v.id=a.verification_id AND v.user_id=a.user_id WHERE v.version_id=%s",
            (target.id,),
        )
        assert set(await pins.fetchall()) == {
            (role, pin)
            for role, group in (("support", support), ("held_out", held), ("negative_control", controls))
            for pin in group
        }

"""UM-010 controlled-vocabulary inference and public-call boundary controls."""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from chronamind_cognition.facets import infer_facet, propose_durable_facet, propose_facet
from custom_memory_engine.api.entry import Call, EntryError
from custom_memory_engine.api.facet_predicate import FacetPredicate, Observation, read_observation
from custom_memory_engine.model.axes import FACETS
from tests.test_api_entry import ctx, engine

SCOPE = "/u/alice/"
METHOD = {"id": "m", "version": "1", "params_hash": "hash"}
CASES = (
    ("preference", "feedback_format", "bullets", "I chose bullets for feedback."),
    ("goal", "work_goal", "finish_milestone", "My goal is to finish the milestone."),
    ("constraint", "meeting_time", "after_10", "I need meetings after 10."),
    ("context", "work_context", "planning", "I am planning."),
    ("decision_pattern", "proposal_choice", "preserve_evaluation", "I chose to preserve evaluation."),
    ("meta_preference", "conflict_feedback", "ask_first", "Please ask first about goal conflicts."),
)


@pytest.mark.parametrize(("facet", "slot", "value", "sentence"), CASES)
async def test_facet_workflow_reads_sources_and_submits_only_an_idempotent_inference(
    facet: str, slot: str, value: str, sentence: str
) -> None:
    seen: list[Call] = []
    sut = engine(handler_calls=seen)

    async def grounded(call: Call) -> object:
        return SimpleNamespace(
            scope_path=SCOPE, kind="episode", lifecycle="observed", channel="facts", content=sentence
        )

    sut.register("get", grounded)
    args = dict(scope=SCOPE, slot=slot, source_ids=("a1", "a2"), method=METHOD)
    for _ in range(2):
        assert await infer_facet(sut, ctx("B"), scope=SCOPE, slot=slot, source_ids=("a1", "a2"), method=METHOD) == {
            "ok": "infer"
        }
    assert [call.operation.name for call in seen] == ["infer", "infer"]
    first, second = [call.arguments for call in seen]
    assert first == second
    assert first["predicate"] == {"facet": facet, "slot": slot, "value": value}
    assert first["sources"] == args["source_ids"]
    assert first["scope"] == SCOPE
    assert first["ledger"] == {"support": 2, "counter": 0, "undetermined": 0, "opportunity": 2}


def test_predicate_vocabulary_rejects_sensitive_and_unknown_values_even_inside_approved_facets() -> None:
    assert set(FACETS) == {row[0] for row in CASES}
    for facet, slot, value in (
        ("preference", "religion", "x"),
        ("context", "work_context", "race"),
        ("inferred_preference", "feedback_format", "bullets"),
        ("preference", "conflict_feedback", "ask_first"),
    ):
        with pytest.raises(ValidationError):
            FacetPredicate.model_validate(dict(facet=facet, slot=slot, value=value))
    assert read_observation("e", SCOPE, "She said: I am planning.") is None


def test_contradictions_noise_and_replayed_sources_cannot_inflate_support() -> None:
    def propose(values: list[str | None]):
        items = [Observation(str(i), SCOPE, "feedback_format", v) for i, v in enumerate(values)]
        return propose_facet([*items, items[-1]], scope=SCOPE, slot="feedback_format")

    assert propose(["prose"]) is None
    assert propose(["prose", "prose", "bullets", None]) is None
    got = propose(["bullets", "prose", "prose", "bullets", None, "prose"])
    assert got is not None and got.predicate.value == "prose"
    assert got.sources == ("1", "2", "3", "4", "5")
    assert got.ledger == dict(support=3, counter=1, undetermined=1, opportunity=5)
    with pytest.raises(ValueError, match="scope_invalid"):
        propose_facet([Observation("x", "/u/bob/", "feedback_format", "prose")], scope=SCOPE, slot="feedback_format")


async def test_unreadable_or_deleted_sources_refuse_and_hypothesis_sources_cannot_bootstrap_inference() -> None:
    seen: list[Call] = []
    sut = engine(handler_calls=seen)

    async def hypothesis(call: Call) -> object:
        return SimpleNamespace(
            scope_path=SCOPE,
            kind="abstraction",
            lifecycle="inferred",
            channel="hypotheses",
            content="I chose bullets for feedback.",
        )

    sut.register("get", hypothesis)

    async def run(tier: str, ids: tuple[str, ...]) -> object:
        return await infer_facet(sut, ctx(tier), scope=SCOPE, slot="feedback_format", source_ids=ids, method=METHOD)

    assert await run("B", ("a1", "a2")) is None
    for tier, ids in (("C", ("a1", "a2")), ("B", ("a1", "missing")), ("B", ("a1", "bobs"))):
        with pytest.raises(EntryError) as failure:
            await run(tier, ids)
        assert failure.value.code == "forbidden"
    assert seen == []


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (("blue",), None),
        (("blue", "blue", "amber"), None),
        (("blue", "amber", "blue"), "blue"),
        (("blue", "amber", "amber"), "amber"),
        (("blue", "amber", "red"), None),
        (("blue", "blue", None), None),
        (("blue", None, "blue"), "blue"),
    ],
)
def test_durable_preference_uses_the_complete_window(values, expected) -> None:
    observations = [Observation(str(i), SCOPE, "context_2", value) for i, value in enumerate(values)]
    result = propose_durable_facet(observations, scope=SCOPE, slot="context_2")
    assert (result.predicate.value if result else None) == expected
    if result:
        assert result.sources == tuple(item.source_id for item in observations)
        assert result.undetermined == values.count(None)
        assert result.counter == len(values) - values.count(expected) - values.count(None)


def test_durable_preference_requires_distinct_scoped_slot_observations() -> None:
    item = Observation("a", SCOPE, "context_2", "blue")
    other = Observation("b", SCOPE, "context_2", "blue")
    for missing in (None, other, Observation("c", SCOPE, "context_0", "blue")):
        assert propose_durable_facet([item, missing, other], scope=SCOPE, slot="context_2") is None
    with pytest.raises(ValueError, match="scope_invalid"):
        propose_durable_facet([item, other], scope="/u/bob/", slot="context_2")


def test_stable_evidence_can_accumulate_past_the_five_turn_change_detector() -> None:
    observations = [Observation(str(i), SCOPE, "feedback_format", "bullets") for i in range(40)]
    candidate = propose_facet(observations, scope=SCOPE, slot="feedback_format")
    assert candidate is not None and candidate.support == 40
    changed = [*observations, *(Observation(str(i), SCOPE, "feedback_format", "prose") for i in range(40, 45))]
    revised = propose_facet(changed, scope=SCOPE, slot="feedback_format")
    assert revised is not None and revised.predicate.value == "prose" and revised.support == 5
    assert "0" not in revised.sources

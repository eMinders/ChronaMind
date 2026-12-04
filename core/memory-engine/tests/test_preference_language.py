"""Synthetic feedback language v1. Authored wire responses are provider doubles, never model predictions."""

import hashlib
import json

import httpx
import pytest

from chronamind_cognition.facets import propose_facet
from custom_memory_engine.api.facet_predicate import read_observation
from custom_memory_engine.integrations.openai_compatible import ChatClient, OpenAiCompatibleExtractor, parse_extraction
from custom_memory_engine.semantic.contracts import ExtractionRequest

WHEN = "2026-03-10T09:00:00+00:00"
SCOPE = "/u/alice/"
USUAL = "I normally want bullet points in my reviews"
TODAY = "today please use paragraphs for the board packet"
MIXED = f"{USUAL}, but {TODAY}."
CHANGE = "From now on, write my reviews in paragraphs."
MAYBE = "Maybe paragraphs would read better? I'm still deciding."


def proposal(quote: str, scope: str, **overrides: object) -> dict[str, object]:
    return {
        "kind": "claim",
        "content": "A model paraphrase that must never become the preference.",
        "quote": quote,
        "um_facet": "preference",
        "semantic_slot": "feedback_format",
        "cardinality": "single",
        "assertion_mode": "asserted",
        "preference_scope": scope,
        **overrides,
    }


async def extract(turn: str, claims: list[dict[str, object]], *, prompt_version: str | None = None):
    def reply(request: httpx.Request) -> httpx.Response:
        prompt = json.loads(request.content)["messages"]
        expected_digest = {
            "extract-v3": "687e55606ec4b78a6828ede46c1941c8fbb640030875d03b7d2e9c2668f0f747",
            "extract-v4": "43b6307de006be3ad80b8e7c75f7a77b89a09fcbdb7abc402c1c28e9a8637378",
        }[prompt_version or "extract-v3"]
        assert hashlib.sha256(prompt[0]["content"].encode()).hexdigest() == expected_digest
        assert turn in prompt[-1]["content"] and WHEN in prompt[-1]["content"]
        text = json.dumps({"claims": claims})
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})

    client = ChatClient(
        base_url="http://double", api_key="fixture", model="synthetic", transport=httpx.MockTransport(reply)
    )
    try:
        extractor = (
            OpenAiCompatibleExtractor(client, prompt_version=prompt_version)
            if prompt_version is not None
            else OpenAiCompatibleExtractor(client)
        )
        return await extractor.extract(ExtractionRequest(turn, WHEN))
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    ("turn", "replies", "expected"),
    [
        (MIXED, [proposal(USUAL, "current_default"), proposal(TODAY, "exception")], [USUAL]),
        (CHANGE, [proposal(CHANGE, "current_default")], [CHANGE]),
        (TODAY, [proposal(TODAY, "exception")], []),
        (MAYBE, [proposal(MAYBE, "unresolved", assertion_mode="hedged")], []),
        (MIXED, [proposal(USUAL, "current_default"), proposal(TODAY, "current_default")], []),
        (MIXED, [proposal(TODAY, "current_default"), proposal(USUAL, "current_default")], []),
        (MIXED, [proposal(USUAL, "current_default"), proposal(USUAL, "exception")], []),
        (MIXED, [proposal(USUAL, "current_default"), proposal("tomorrow in the office", "exception")], []),
        (CHANGE, [proposal("I always want bullet points.", "current_default")], []),
        (CHANGE, [proposal(CHANGE, "current_default", assertion_mode="probably")], []),
        (CHANGE, [proposal(CHANGE, "current_default", temporal={"valid_until": "2026-03-11T00:00:00Z"})], []),
    ],
)
async def test_wire_double_routes_grounded_defaults_only(turn, replies, expected) -> None:
    result = await extract(turn, replies)
    assert [item.content for item in result.claims] == expected
    assert all(item.content == item.verbatim_quote for item in result.claims)


@pytest.mark.parametrize(
    ("history", "current", "scope", "promoted"),
    [
        ("I used to take the stairs.", "Use the lift for my regular route.", "current_default", True),
        ("I used the lift twice.", "Take the lift just for this visit.", "exception", False),
        ("I've tried the lift and the stairs.", "I'm still weighing both routes.", "unresolved", False),
    ],
)
async def test_candidate_sends_frozen_prompt_and_parses_synthetic_scope_proposals(history, current, scope, promoted):
    result = await extract(
        f"{history} {current}", [proposal(current, scope, semantic_slot="travel_route")], prompt_version="extract-v4"
    )
    assert result.extractor_version == "synthetic/extract-v4"
    assert [claim.content for claim in result.claims] == ([current] if promoted else [])


async def test_mixed_fact_and_default_with_entity_survive_and_legacy_claims_still_parse() -> None:
    default = "From now on I want paragraphs for Acme reviews."
    other: dict[str, object] = {"content": "The speaker works at Acme.", "quote": "I work at Acme."}
    turn = f"{other['quote']} {default}"
    result = await extract(turn, [other, proposal(default, "current_default", entities=[{"mention": "Acme"}])])
    assert [item.content for item in result.claims] == [other["content"], default]
    assert result.claims[1].entities[0].label == "Acme"
    legacy = parse_extraction(
        {"claims": [{**other, "semantic_slot": "feedback_format"}]}, version="v1", fallback_language=None
    )
    assert legacy.claims[0].content == other["content"]


async def test_scoped_preferences_are_adjudicated_independently_by_normalized_slot() -> None:
    editor = "I usually work in Vim."
    exception = "Today I need to use Nano for the workshop."
    turn = f"{editor} {exception} {CHANGE}"
    usual = proposal(editor, "current_default", semantic_slot="preferred-editor")
    temporary = proposal(exception, "exception", semantic_slot="Preferred Editor")
    feedback = proposal(CHANGE, "current_default")
    result = await extract(turn, [usual, temporary, feedback])
    assert [(c.semantic_slot, c.content) for c in result.claims] == [
        ("preferred_editor", editor),
        ("feedback_format", CHANGE),
    ]
    conflicting = {**temporary, "preference_scope": "current_default"}
    assert [c.content for c in (await extract(turn, [conflicting, feedback, usual])).claims] == [CHANGE]
    missing = {**temporary, "preference_scope": None, "semantic_slot": None}
    assert not (await extract(exception, [missing])).claims


@pytest.mark.parametrize("reverse", [False, True])
async def test_named_subject_claim_does_not_compete_with_speakers_default(reverse: bool) -> None:
    other = "Jo prefers feedback in prose."
    turn = f"{USUAL}. {other}"
    person = proposal(other, "current_default", entities=[{"mention": "Jo"}], subject_mention="Jo")
    person.update(preference_scope=None, content=other)
    claims = [person, proposal(USUAL, "current_default")]
    result = await extract(turn, claims[::-1] if reverse else claims)
    assert {(c.subject_mention, c.content) for c in result.claims} == {("Jo", other), (None, USUAL)}
    invalid = {**person, "subject_mention": 41}
    assert not (await extract(other, [invalid])).claims


def test_identical_choices_alone_cannot_identify_exception_or_default_change() -> None:
    observations = []
    for i, choice in enumerate(("bullets", "bullets", "bullets", "bullets", "prose")):
        item = read_observation(str(i), SCOPE, f"I chose {choice} for feedback.")
        assert item is not None
        observations.append(item)
    result = propose_facet(observations, scope=SCOPE, slot="feedback_format")
    assert result is not None and result.predicate.value == "bullets"
    assert result.ledger == {"support": 4, "counter": 1, "undetermined": 0, "opportunity": 5}

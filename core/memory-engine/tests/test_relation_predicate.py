"""Deterministic relation grounding used by discovery and the infer ledger."""

import pytest

from custom_memory_engine.api.relation_predicate import RelationPredicate


@pytest.mark.parametrize(
    ("predicate", "text", "expected"),
    [
        ({"context": "planning", "outcome": "I use bullets"}, "When planning, I use bullets.", "support"),
        ({"context": "planning", "outcome": "I use bullets"}, "I use bullets when planning.", "support"),
        ({"context": "planning", "outcome": "I use bullets"}, "If planning, then I use bullets.", "support"),
        ({"context": "planning", "outcome": "I use bullets"}, "When planning, I do not use bullets.", "counter"),
        (
            {"context": "planning", "outcome": "I use bullets"},
            "It is false that I use bullets when planning.",
            "counter",
        ),
        (
            {"context": "planning", "outcome": "I use bullets"},
            "If planning, I cannot tell whether I use bullets.",
            "undetermined",
        ),
        ({"context": "التخطيط", "outcome": "أستخدم النقاط"}, "عندما التخطيط، أستخدم النقاط.", "support"),
        ({"context": "التخطيط", "outcome": "أستخدم النقاط"}, "إذا التخطيط، فـ أستخدم النقاط.", "support"),
        ({"context": "planning", "outcome": "I use bullets"}, "When planning، I use bullets.", "support"),
    ],
)
def test_explicit_english_arabic_and_code_switched_relations_are_grounded(predicate, text, expected) -> None:
    assert RelationPredicate.model_validate(predicate).observation(text) == expected


def test_related_or_quoted_text_is_not_grounded() -> None:
    predicate = RelationPredicate(context="planning", outcome="I use bullets")
    assert predicate.observation('Someone said "When planning, I use bullets."') is None
    assert predicate.observation("When drafting, I use bullets.") is None
    assert predicate.observation("When planning, I might use bullets.") is None

"""Post-hoc decoder regressions using the committed delivery v4 and paced calendar v3 documents."""

import json
from pathlib import Path

import pytest

from custom_memory_engine.integrations.openai_compatible import extraction_messages, parse_extraction
from custom_memory_engine.semantic.contracts import ExtractionRequest

VERSION = "extract-v4-anchored"
WHEN = "2026-03-11T15:30:00+00:00"


def development_row(stream):
    return json.loads((Path(__file__).parent / "fixtures" / "ergo_anchored_development.json").read_text())[stream]


def preferences(row, when=WHEN, version=VERSION):
    result = parse_extraction(
        row["document"],
        source=row["text"],
        version=f"ergo-1-0/{version}",
        fallback_language=None,
        occurred_at=when,
        decoder_version=version,
    )
    return [claim for claim in result.claims if claim.um_facet == "preference"]


@pytest.mark.parametrize("stream", ["microphone", "calendar"])
def test_replay_uses_identical_prompt_and_turn_time(stream):
    row = development_row(stream)
    request = ExtractionRequest(row["text"], WHEN)
    assert extraction_messages(request, prompt_version=VERSION) == extraction_messages(
        request, prompt_version="extract-v4"
    )
    assert not preferences(row, version="extract-v4")
    row["document"]["claims"].reverse()
    (claim,) = preferences(row)
    assert claim.temporal.start is None and claim.temporal.end is None
    assert claim.content == claim.verbatim_quote


@pytest.mark.parametrize("when", [None, "malformed", "2026-03-11", "2026-03-11T15:30:00", "2026-03-16T09:00:00Z"])
def test_untrusted_or_inconsistent_timestamp(when):
    assert not preferences(development_row("microphone"), when)


def test_utc_midnight_crossing_and_missing_context():
    row = development_row("calendar")
    assert len(preferences(row, "2026-03-12T00:30:00+02:00")) == 1
    row["text"] = "I also want a weekly letter. " + row["text"]
    assert not preferences(row)


@pytest.mark.parametrize("qualifier", [" if available", " or maybe a letter", " tomorrow", " unless postponed"])
def test_a_qualified_current_clause_stays_an_episode_even_when_quoted_entirely(qualifier):
    row = development_row("calendar")
    current = row["document"]["claims"][-1]
    row["text"] = row["text"].replace(current["quote"], current["quote"] + qualifier)
    current["quote"] += qualifier
    assert not preferences(row)


@pytest.mark.parametrize(
    "change",
    [
        "wrong_date",
        "future",
        "negative",
        "conditional",
        "unresolved",
        "unquoted_tail",
        "missing_quote",
        "mode",
        "entity",
        "duplicate",
        "overlap",
        "ambiguous_history",
        "wrong_history_end",
        "open_history",
    ],
)
def test_invalid_proposals_cannot_promote(change):
    row = development_row("calendar")
    history, exception, current = row["document"]["claims"]
    if change in {"wrong_date", "future"}:
        current["temporal"]["valid_from"] = "2026-03-10" if change == "wrong_date" else "2026-03-12"
    elif change in {"negative", "conditional", "unresolved", "unquoted_tail", "missing_quote"}:
        replacements = {
            "negative": "not " + current["quote"],
            "conditional": "if available, " + current["quote"],
            "unresolved": current["quote"] + " or perhaps a text",
            "unquoted_tail": current["quote"] + " just once",
            "missing_quote": "another choice",
        }
        row["text"] = row["text"].replace(current["quote"], replacements[change])
    elif change == "mode":
        current["assertion_mode"] = "planned"
    elif change == "entity":
        current["entities"].append({"mention": "Acme"})
    elif change == "duplicate":
        row["document"]["claims"].append(current.copy())
    elif change == "overlap":
        exception["quote"] = current["quote"]
    elif change == "ambiguous_history":
        history["preference_scope"] = "unresolved"
    else:
        history["temporal"]["valid_until"] = "2026-03-10" if change == "wrong_history_end" else None
    assert not preferences(row)

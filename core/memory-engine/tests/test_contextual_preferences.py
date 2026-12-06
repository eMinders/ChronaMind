"""Offline decoder and deployment controls for the contextual prompt."""

from dataclasses import replace

import pytest

from custom_memory_engine.integrations.openai_compatible import (
    OpenAiCompatibleExtractor,
    extraction_messages,
    parse_extraction,
)
from custom_memory_engine.semantic.contracts import ExtractionRequest, PreferenceOffer, PreferenceTarget
from custom_memory_engine.worker import settings_from_environment
from tests.test_preference_language import CHANGE, TODAY, WHEN, proposal
from tests.test_worker_settings import BASE

VERSION = "extract-v6-contextual-preference"
OFFER = PreferenceOffer("handle", "internal_id", "review_format", "The old literal.", "/u/alice/")


def decode(claims, *, text=CHANGE):
    return parse_extraction(
        {"claims": claims}, version=VERSION, fallback_language=None, source=text, decoder_version=VERSION
    )


def test_context_is_present_only_in_the_opt_in_prompt_and_uses_opaque_handles():
    req = ExtractionRequest(CHANGE, WHEN, preference_offers=(OFFER,))
    v6 = extraction_messages(req, prompt_version=VERSION)
    for version in ("extract-v3", "extract-v4", "extract-v4-anchored", "extract-v5"):
        assert extraction_messages(req, prompt_version=version) == extraction_messages(
            replace(req, preference_offers=()), prompt_version=version
        )
    assert v6[0]["content"].startswith(extraction_messages(req, prompt_version="extract-v5")[0]["content"])
    assert OFFER.literal in v6[1]["content"] and OFFER.handle in v6[1]["content"]
    assert OFFER.version_id not in repr(v6) and OFFER.scope_path not in repr(v6)
    assert not settings_from_environment(BASE).contextual_preference_extraction
    enabled = settings_from_environment({**BASE, "CME_CONTEXTUAL_PREFERENCE_EXTRACTION": "1"})
    assert enabled.contextual_preference_extraction and isinstance(enabled.extractor, OpenAiCompatibleExtractor)
    assert enabled.extractor.prompt_version == VERSION


@pytest.mark.parametrize("bad", [False, "handle", {}, {"handle": "handle", "relation": "update", "claim_index": True}])
def test_a_malformed_target_cannot_fall_back_to_a_new_claim(bad):
    assert not decode([proposal(CHANGE, "current_default", target=bad)]).claims


def test_competing_claims_cannot_select_one_handle_by_array_order():
    other = "Use captions for my ordinary calls."
    claims = [
        proposal(
            quote,
            "current_default",
            semantic_slot=slot,
            target={"handle": OFFER.handle, "relation": "update", "claim_index": i},
        )
        for i, (quote, slot) in enumerate(((CHANGE, "review_style"), (other, "caption_style")))
    ]
    assert not decode(claims, text=f"{CHANGE} {other}").claims


def test_selected_claim_indices_bind_to_the_raw_array_before_filtering():
    exception = proposal(TODAY, "exception", target=None)
    target = {"handle": OFFER.handle, "relation": "update", "claim_index": 1}
    selected = proposal(CHANGE, "current_default", target=target)
    result = decode([exception, selected], text=f"{TODAY}. {CHANGE}")
    assert [c.preference_target for c in result.claims] == [PreferenceTarget(OFFER.handle, "update", 0)]
    assert not decode(
        [exception, {**selected, "target": {**target, "claim_index": 0}}], text=f"{TODAY}. {CHANGE}"
    ).claims
    assert not decode([proposal(OFFER.literal, "current_default", target=None)]).claims

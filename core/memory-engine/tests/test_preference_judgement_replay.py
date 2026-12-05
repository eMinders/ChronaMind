"""Adjudication must preserve the evidence and add no database pass on an empty extraction."""

from dataclasses import replace
from unittest.mock import AsyncMock

from custom_memory_engine.semantic import judgements
from custom_memory_engine.semantic.contracts import AdjudicatedRelation, ExtractedClaim, ExtractionResult


async def test_shared_wording_preserves_each_claims_evidence_and_answer():
    prior = (("current", "Keep comments in my notebook."),)
    standing = ExtractedClaim("Send written feedback.", "Please write all future feedback.")
    temporary = replace(standing, verbatim_quote="Please write feedback for this one review.")
    extraction = ExtractionResult((standing, temporary), "test")
    judge = AsyncMock()
    update = AdjudicatedRelation("current", "update")
    unrelated = AdjudicatedRelation("current", "unrelated")
    judge.adjudicate.side_effect = [(update,), (unrelated,)]

    async def record(embedder, relations, entities):
        for claim in extraction.claims:
            await relations.adjudicate(claim, prior, language="en")

    sheet = await judgements.prepare(extraction, record, embedder=None, adjudicator=judge, entity_adjudicator=None)
    replay = sheet.replay_relations()
    assert judge.adjudicate.await_count == 2
    assert await replay.adjudicate(standing, prior, language="en") == (update,)
    assert await replay.adjudicate(temporary, prior, language="en") == (unrelated,)
    assert await replay.adjudicate(standing, prior, language="fr") == ()


async def test_empty_extraction_has_no_questions_and_skips_the_rollback_transaction():
    record = AsyncMock()
    sheet = await judgements.prepare(
        ExtractionResult((), "test"), record, embedder=None, adjudicator=AsyncMock(), entity_adjudicator=AsyncMock()
    )
    record.assert_not_awaited()
    assert sum(sheet.asked.values()) == 0

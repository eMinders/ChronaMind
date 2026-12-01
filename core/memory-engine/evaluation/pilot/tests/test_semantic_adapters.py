"""Synthetic checks for the W5 semantic adapters."""

import pytest

from custom_memory_engine.semantic.contracts import ExtractedClaim, ExtractionResult
from evaluation.pilot.semantic_adapters import (
    EngineVerification,
    ScheduledChoice,
    ScheduledRecommendation,
    ScheduledSupport,
    SemanticPAdapter,
    SemanticPLabel,
    SemanticSource,
    UserSchedule,
    score_semantic_p,
    score_user_schedule,
)
from evaluation.user_model.metrics import GroundTruth, PreferenceSnapshot


def claim(content: str, quote: str, slot: str | None) -> ExtractedClaim:
    return ExtractedClaim(content=content, verbatim_quote=quote, semantic_slot=slot)


def verification(*, admitted: bool = True, outcome: str = "verified") -> EngineVerification:
    return EngineVerification(
        outcome=outcome,
        admitted=admitted,
        confidence_lower=0.95,
        coverage=0.8,
        refutation_attempts=3,
        negative_control_clean=True,
        opportunity=10,
    )


def test_semantic_adapter_marks_grounding_failures_before_scoring() -> None:
    source = SemanticSource(source_ref="s1", source_text="I prefer tea every morning.")
    adapter = SemanticPAdapter(
        lambda _: ExtractionResult(
            claims=(
                claim("I prefer tea every morning.", "prefer tea", "drink"),
                claim("I prefer coffee every morning.", "prefer coffee", "drink"),
            ),
            extractor_version="synthetic-1",
        )
    )

    candidates = adapter.prepare((source,))

    assert candidates[0].grounded
    assert not candidates[1].grounded
    assert candidates[1].grounding_reasons == ("quote_not_in_source",)
    result = score_semantic_p(
        candidates,
        (
            SemanticPLabel(
                source_ref="s1",
                slot=0,
                expected_semantic_slot="drink",
                expected_scope=None,
                expected_outcome="asserted",
                verification=verification(),
            ),
            SemanticPLabel(
                source_ref="s1",
                slot=1,
                expected_semantic_slot="drink",
                expected_scope=None,
                expected_outcome="asserted",
                verification=verification(),
            ),
        ),
        source_count=1,
        expected_slots={"s1": 2},
    )
    assert result.false_admissions == 0
    assert result.admitted == 1
    assert result.matched == 1
    assert result.precision == 1


def test_semantic_scoring_preserves_zero_admission_as_undefined() -> None:
    source = SemanticSource(source_ref="s1", source_text="The weather is mild.")
    adapter = SemanticPAdapter(
        lambda _: ExtractionResult(
            claims=(claim("I prefer tea.", "prefer tea", "drink"),), extractor_version="synthetic-1"
        )
    )
    candidates = adapter.prepare((source,))
    result = score_semantic_p(
        candidates,
        (
            SemanticPLabel(
                source_ref="s1",
                slot=0,
                expected_semantic_slot="drink",
                expected_scope=None,
                expected_outcome="asserted",
                verification=verification(admitted=False),
            ),
        ),
        source_count=1,
        expected_slots={"s1": 1},
    )
    assert result.admitted == 0
    assert result.precision is None
    assert result.false_admissions == 0


def test_user_schedule_scores_fallback_abstention_and_conditional_um5() -> None:
    truth = GroundTruth(
        snapshots=(PreferenceSnapshot(time_point=0, preferences={"drink": "tea"}),),
    )
    report = score_user_schedule(
        UserSchedule(
            user_id="u1",
            noise="consistent",
            choices=(
                ScheduledChoice(
                    time_point=20,
                    preferred_action="tea",
                    chosen_action="tea",
                    personalized=True,
                    offered_category="hot",
                ),
                ScheduledChoice(
                    time_point=21,
                    preferred_action="coffee",
                    chosen_action="tea",
                    personalized=False,
                    offered_category="cold",
                ),
                ScheduledChoice(time_point=22, preferred_action="tea", offered_category="hot"),
            ),
            recommendations=(
                ScheduledRecommendation(time_point=20, accepted=True, emitted=True),
                ScheduledRecommendation(time_point=21, accepted=None, emitted=False),
            ),
            support=(ScheduledSupport(time_point=20, expected=("precedent",), surfaced=("precedent",)),),
        ),
        truth,
    )
    cells = {cell.metric_id: cell for cell in report.metrics}
    assert cells["UM5"].numerator == 1
    assert cells["UM5"].denominator == 3
    assert cells["UM5"].missing == 1
    assert report.conditional_um5.denominator == 1
    assert report.conditional_um5.numerator == 1
    assert report.conditional_um5.denominator == 1
    assert report.abstentions == 1
    assert report.offered_categories == ("cold", "hot")
    assert cells["UM6"].numerator == 1
    assert cells["UM6"].denominator == 2
    assert cells["UM6"].missing == 1
    assert report.conditional_um6.denominator == 1
    assert cells["UM7"].numerator == 1
    assert report.conditional_um6.denominator == 1
    assert report.conditional_um7.denominator == 1


def test_user_schedule_rejects_empty_scheduled_choices() -> None:
    truth = GroundTruth(snapshots=(PreferenceSnapshot(time_point=0, preferences={}),))
    with pytest.raises(ValueError, match="scheduled_choices_required"):
        score_user_schedule(UserSchedule(user_id="u1", noise="change", choices=()), truth)

"""``apps/api/app/services/memory_slots.py``: the language-independent decision rules over a model's slot extraction (``V2-D121``).

A false "single" silently retires a true belief; a false "multi" only leaves an old one standing. So every check here is
a way the model's answer is *refused*, and each is shown in Arabic, English and mixed-language text: none of the checks
may depend on a language. The model's own understanding is measured separately, against a real model
(``tests/live/test_memory_slots_live.py``).
"""

from __future__ import annotations

import pytest
from langchain_core.messages import BaseMessage
from langchain_core.runnables.config import RunnableConfig

import app.services.memory_slots as memory_slots
from app.services.memory_slots import (
    EMPLOYER,
    MULTI,
    NAME,
    RESIDENCE,
    SLOT_VOCABULARY,
    LLMSlotClassifier,
    QUESTION,
    NullSlotClassifier,
    SlotClassification,
    SlotExtraction,
    build_messages,
    configured_classifier,
    decide,
    is_grounded,
)
from tests.slot_fakes import current, recorded_classifier

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    """Run the async tests on asyncio."""
    return "asyncio"


def extraction(**fields: object) -> SlotExtraction:
    """A current residence statement, with ``fields`` overridden."""
    base: dict[str, object] = {
        "slot": RESIDENCE,
        "temporal_status": "current",
        "subject_is_speaker": True,
        "value": "Paris",
        "confidence": 0.95,
    }
    return SlotExtraction.model_validate(base | fields)


ACCEPTED = [
    ("I moved to Paris", extraction(value="Paris"), RESIDENCE),
    ("انتقلت إلى باريس", extraction(value="باريس"), RESIDENCE),
    ("أنا ساكن في Berlin دلوقتي", extraction(value="Berlin"), RESIDENCE),
    ("I work at شركة المراعي now", extraction(slot=EMPLOYER, value="شركة المراعي"), EMPLOYER),
    ("اسمي أحمد", extraction(slot=NAME, value="أحمد"), NAME),
    ("My name is José", extraction(slot=NAME, value="José"), NAME),
    # a correction is a current statement; the value is the corrected one
    ("No sorry, I meant Paris, not Berlin.", extraction(value="Paris"), RESIDENCE),
    ("لا، قصدي باريس مش برلين", extraction(value="باريس"), RESIDENCE),
]


@pytest.mark.parametrize(("message", "answer", "slot"), ACCEPTED)
def test_a_grounded_current_statement_of_the_speakers_slot_is_single_valued_in_any_language(
    message: str, answer: SlotExtraction, slot: str
) -> None:
    assert decide(message, answer) == SlotClassification("single", slot)


REFUSED = [
    # a former value is history, not the current state
    ("I lived in Berlin in 2010", extraction(temporal_status="past", value="Berlin")),
    ("كنت ساكن في برلين سنة ٢٠١٠", extraction(temporal_status="past", value="برلين")),
    # plans, wishes and denials (a question is QUESTION: see below)
    ("Next year I will move to Rome", extraction(temporal_status="future", value="Rome")),
    ("لو كنت أعيش في روما", extraction(temporal_status="hypothetical", value="روما")),
    ("I don't live in Berlin anymore", extraction(temporal_status="negated", value="Berlin")),
    # someone else's attribute
    ("My sister lives in Cairo", extraction(subject_is_speaker=False, value="Cairo")),
    ("أختي ساكنة في القاهرة", extraction(subject_is_speaker=False, value="القاهرة")),
    # a value the message never says: translated, transliterated or invented
    ("انتقلت إلى باريس", extraction(value="Paris")),
    ("I moved to Paris", extraction(value="باريس")),
    ("I moved to the city of light", extraction(value="Paris")),
    # no slot, or not confident
    ("I love Paris in spring", extraction(slot="none", value="")),
    ("I think I might be in Paris", extraction(value="Paris", confidence=0.5)),
]


@pytest.mark.parametrize(("message", "answer"), REFUSED)
def test_a_past_planned_negated_foreign_ungrounded_or_unsure_answer_is_multi(
    message: str, answer: SlotExtraction
) -> None:
    assert decide(message, answer) == MULTI == SlotClassification("multi", None)


QUESTIONS = [
    ("Where do I live?", extraction(temporal_status="question", slot="none", value="")),
    ("أين أسكن؟", extraction(temporal_status="question", slot="none", value="")),
    ("هل تعرف أين أسكن؟", extraction(temporal_status="question", value="")),
    # a question that names a value is still a question: it never becomes the user's residence
    ("Do I still live in Berlin?", extraction(temporal_status="question", value="Berlin")),
    ("انا لسه ساكن في Berlin؟", extraction(temporal_status="question", value="Berlin")),
]


@pytest.mark.parametrize(("message", "answer"), QUESTIONS)
def test_a_confident_question_is_not_a_claim_and_never_single_in_any_language(
    message: str, answer: SlotExtraction
) -> None:
    """#320: a question states nothing about the user, so nothing is asserted for it."""
    decided = decide(message, answer)
    assert decided == QUESTION
    assert (decided.cardinality, decided.semantic_slot, decided.claim) == ("multi", None, False)


def test_an_unsure_question_answer_is_still_a_claim_so_a_statement_is_never_dropped() -> None:
    """Control for the test above: withholding a claim needs the same confidence as a supersession."""
    unsure = extraction(temporal_status="question", slot="none", value="", confidence=0.5)
    assert decide("I moved to Paris?", unsure) == MULTI
    assert decide("I moved to Paris?", unsure).claim


@pytest.mark.parametrize(("message", "answer", "slot"), ACCEPTED)
def test_every_statement_is_still_a_claim(message: str, answer: SlotExtraction, slot: str) -> None:
    del slot
    assert decide(message, answer).claim


@pytest.mark.parametrize(("message", "answer"), REFUSED)
def test_every_refused_answer_is_still_a_claim(message: str, answer: SlotExtraction) -> None:
    assert decide(message, answer).claim


async def test_a_disabled_or_failed_classifier_never_withholds_a_claim() -> None:
    async def failing(messages: list[BaseMessage], config: RunnableConfig) -> SlotExtraction:
        raise RuntimeError("provider down")

    assert (await NullSlotClassifier().classify("Where do I live?", [])).claim
    assert (await LLMSlotClassifier(failing).classify("Where do I live?", [])).claim


def test_grounding_is_unicode_normalized_not_language_specific() -> None:
    # case, compatibility forms, Arabic diacritics (tashkeel) and edge punctuation do not change the value
    assert is_grounded("berlin", "I live in BERLIN.")
    assert is_grounded("باريس", "انتقلتُ إلى بَارِيس")
    assert is_grounded("«Paris»", "I moved to Paris")
    assert is_grounded("ＴＯＫＹＯ", "I live in Tokyo")  # full-width compatibility characters (NFKC)
    assert not is_grounded("", "I live in Berlin")
    assert not is_grounded("...", "I live in Berlin")
    assert not is_grounded("Bern", "I live in Belgrade")
    # a one-character value would match almost any message
    assert not is_grounded("i", "I live in Berlin")
    assert not is_grounded("ب", "انتقلت إلى باريس")
    # no word-boundary rule: an attached Arabic preposition still grounds the name
    assert is_grounded("برلين", "أنا ساكن ببرلين")


def test_the_slot_vocabulary_is_closed() -> None:
    assert SLOT_VOCABULARY == {RESIDENCE, EMPLOYER, NAME}


async def test_the_classifier_asks_once_and_applies_the_checks_to_the_answer() -> None:
    classifier, model = recorded_classifier({"انتقلت إلى باريس": current(RESIDENCE, "باريس")})
    assert await classifier.classify("انتقلت إلى باريس", ["أنا ساكن في برلين"]) == SlotClassification(
        "single", RESIDENCE
    )
    assert model.asked == ["انتقلت إلى باريس"]


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, SlotClassification("multi", None, assertion_mode="hypothetical")),
        ({"value": "Lille"}, MULTI),
        ({"confidence": 0.79}, MULTI),
        ({"subject_is_speaker": False}, MULTI),
        ({"slot": "none"}, MULTI),
        ({"temporal_status": "other"}, MULTI),
    ],
)
def test_opt_in_hypothetical_hold_requires_the_grounded_speakers_slot(
    fields: dict[str, object], expected: SlotClassification
) -> None:
    answer = extraction(**({"temporal_status": "hypothetical"} | fields))
    assert decide("Si j'habitais à Paris", answer, temporal_routing=True) == expected
    assert decide("Si j'habitais à Paris", answer) == MULTI


def preference_answer(message: str, **fields: object) -> memory_slots.PreferenceSlotExtraction:
    return memory_slots.PreferenceSlotExtraction.model_validate(
        {
            "slot": "none",
            "value": "",
            "preference_slot": "caption_language",
            "preference_value": "italiano",
            "scope": "standing",
            "subject_is_speaker": True,
            "temporal_status": "current",
            "confidence": 0.95,
            "supporting_clause": message,
            "default_cue": "Por defecto",
            "limiting_context": "",
        }
        | fields
    )


@pytest.mark.parametrize(
    "fields",
    [{"scope": status} for status in ("temporary", "contextual", "uncertain", "hypothetical", "mixed", "other")]
    + [
        {"limiting_context": "en el taller"},
        {"supporting_clause": "italiano"},
        {"supporting_clause": "Por defecto elijo subtítulos"},
        {"preference_value": "Italian"},
        {"preference_value": "ITALIANO"},
        {"default_cue": "italiano"},
        {"default_cue": ""},
        {"confidence": 0.79},
        {"subject_is_speaker": False},
        {"temporal_status": "hypothetical"},
        {"slot": "employer"},
    ],
)
def test_preference_requires_one_current_grounded_speaker_wide_statement(fields: dict[str, object]) -> None:
    message = "Por defecto elijo subtítulos en italiano."
    result = decide(message, preference_answer(message, **fields), preference_capture=True)
    assert result == memory_slots.EPISODE_ONLY


def test_preference_cannot_drop_a_scope_qualifier_or_borrow_a_value_from_context() -> None:
    clause = "Por defecto elijo subtítulos en italiano"
    answer = preference_answer(clause)
    for text in (f"Durante el taller, {clause}", f"{clause} en el taller.", "Me parece bien.", f"«{clause}»"):
        assert decide(text, answer, preference_capture=True) == memory_slots.EPISODE_ONLY
    assert decide(clause + ".", answer, preference_capture=True) == SlotClassification(
        "single", "app_preference_caption_language", preference=True
    )
    assert decide(clause, answer) == MULTI


@pytest.mark.parametrize("enabled", [False, True])
async def test_configured_model_receives_one_matching_schema_and_prompt(
    monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    calls: list[type[SlotExtraction]] = []
    message = "My name is Elin."

    async def record(messages: list[BaseMessage], *, response_format: type[SlotExtraction], **kwargs: object):
        calls.append(response_format)
        assert kwargs["fallback"] is False
        assert ("caption_language" in str(messages[0].content)) == enabled
        fields = current("name", "Elin").model_dump()
        if enabled:
            fields.update(
                preference_slot="none",
                preference_value="",
                scope="other",
                supporting_clause="",
                default_cue="",
                limiting_context="",
            )
        return response_format.model_validate(fields)

    monkeypatch.setattr(memory_slots.settings, "MEMORY_SLOT_PREFERENCE_CAPTURE", enabled)
    monkeypatch.setattr(memory_slots.llm_service, "call", record)
    result = await LLMSlotClassifier(memory_slots.llm_service_extract).classify(message, [])
    assert calls == [memory_slots.PreferenceSlotExtraction if enabled else SlotExtraction]
    assert result == SlotClassification("single", NAME)


@pytest.mark.parametrize(
    ("message", "owner", "scope", "value", "accepted"),
    [
        ("Mon format de retour par défaut est une carte mentale.", "speaker", "standing", "carte mentale", True),
        ("De ahora en adelante mis subtítulos serán en euskera.", "speaker", "standing", "euskera", True),
        ("Her default captions are in Tagalog.", "other", "standing", "Tagalog", False),
        ("My default captions for documentaries are in Tagalog.", "speaker", "contextual", "Tagalog", False),
        ("This time give me feedback as a diagram.", "speaker", "temporary", "diagram", False),
        ("Maybe a diagram would help.", "speaker", "uncertain", "diagram", False),
        ("If I used diagrams for feedback, I'd need a bigger screen.", "speaker", "hypothetical", "diagrams", False),
        ("I like diagrams, but I want a table for this feedback.", "speaker", "mixed", "table", False),
        ("Use the language mentioned earlier.", "speaker", "standing", "Tagalog", False),
        ("Tagalog.", "speaker", "standing", "Tagalog", False),
        ("Mis subtítulos suelen estar en portugués.", "speaker", "standing", "Portuguese", False),
    ],
)
async def test_literal_v2_uses_only_the_preference_branch_and_current_message(
    monkeypatch: pytest.MonkeyPatch, message: str, owner: str, scope: str, value: str, accepted: bool
) -> None:
    monkeypatch.setattr(memory_slots.settings, "MEMORY_SLOT_PREFERENCE_CAPTURE", True)
    monkeypatch.setattr(memory_slots.settings, "MEMORY_SLOT_PREFERENCE_PROFILE", "literal-v2")
    calls = []

    async def recorded(messages, config):  # type: ignore[no-untyped-def]
        calls.append(messages)
        return memory_slots.LiteralSlotExtraction.model_validate(
            {
                "proposal": {
                    "slot": "feedback_format"
                    if value in {"carte mentale", "diagram", "diagrams", "table"}
                    else "caption_language",
                    "value": value,
                    "owner": owner,
                    "scope": scope,
                }
            }
        )

    result = await LLMSlotClassifier(recorded).classify(message, ["assistant: Tagalog"])
    assert result.preference == accepted
    assert result.claim == accepted
    assert len(calls) == 1


def test_literal_v2_cannot_combine_preference_and_legacy_fields() -> None:
    proposal = {"slot": "caption_language", "value": "galego", "scope": "standing", "owner": "speaker"}
    with pytest.raises(ValueError):
        memory_slots.LiteralSlotExtraction.model_validate({"proposal": proposal | {"temporal_status": "past"}})
    with pytest.raises(ValueError):
        memory_slots.LiteralSlotExtraction.model_validate({"proposal": proposal | {"slot": "employer"}})


def test_temporary_scope_instructions_are_opt_in() -> None:
    assert build_messages("Rome", [])[0].content == memory_slots.SYSTEM_PROMPT
    assert "temporary arrangement" in str(build_messages("Rome", [], temporal_routing=True)[0].content)


async def test_any_model_failure_is_multi_and_never_raises() -> None:
    async def failing(messages: list[BaseMessage], config: RunnableConfig) -> SlotExtraction:
        raise RuntimeError("provider down")

    assert await LLMSlotClassifier(failing).classify("I moved to Paris", []) == MULTI


async def test_a_malformed_answer_is_asked_once_more_and_a_second_failure_is_multi() -> None:
    calls: list[int] = []

    async def flaky(messages: list[BaseMessage], config: RunnableConfig) -> SlotExtraction:
        calls.append(1)
        if len(calls) == 1:
            raise ValueError("structured output could not be parsed")
        return extraction(value="Paris")

    assert await LLMSlotClassifier(flaky).classify("I moved to Paris", []) == SlotClassification("single", RESIDENCE)
    assert len(calls) == 2

    async def always_malformed(messages: list[BaseMessage], config: RunnableConfig) -> SlotExtraction:
        calls.append(1)
        raise ValueError("structured output could not be parsed")

    calls.clear()
    assert await LLMSlotClassifier(always_malformed).classify("I moved to Paris", []) == MULTI
    assert len(calls) == 2


async def test_an_empty_or_overlong_message_is_multi_without_a_model_call() -> None:
    classifier, model = recorded_classifier({})
    assert await classifier.classify("   ", []) == MULTI
    assert await classifier.classify("I moved to Paris " * 100, []) == MULTI
    assert model.asked == []


async def test_the_null_classifier_is_always_multi() -> None:
    assert await NullSlotClassifier().classify("I moved to Paris", []) == MULTI


def test_the_settings_select_the_classifier(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import settings

    monkeypatch.setattr(settings, "MEMORY_SLOT_CLASSIFIER", "off")
    assert isinstance(configured_classifier(), NullSlotClassifier)
    monkeypatch.setattr(settings, "MEMORY_SLOT_CLASSIFIER", "llm")
    assert isinstance(configured_classifier(), LLMSlotClassifier)
    # a model the app's registry does not serve is refused once, here, not on every turn
    monkeypatch.setattr(settings, "MEMORY_SLOT_CLASSIFIER_MODEL", "no-such-model")
    assert isinstance(configured_classifier(), NullSlotClassifier)


def test_the_model_sees_recent_context_but_labels_only_the_newest_message() -> None:
    messages = build_messages("No, Paris.", ["a", "b", "c", "d", "Do you still live in Berlin?", ""])
    prompt = str(messages[-1].content)
    assert prompt.endswith("Message to label:\nNo, Paris.")
    assert "- Do you still live in Berlin?" in prompt
    assert "- a\n" not in prompt  # only the last four non-blank context messages
    # the instructions name no language and contain no per-language keyword list
    assert "any language" in str(messages[0].content)


class _LoggerSpy:
    """Records every log call. ``exception`` is recorded separately: its traceback is what carried the content."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, object]]] = []

    def __getattr__(self, level: str):  # noqa: ANN204 - info/warning/exception/... all record
        def record(event: str, *args: object, **fields: object) -> None:
            self.calls.append((level, event, {"args": args, **fields}))

        return record


async def test_a_failed_classification_logs_no_message_content(monkeypatch: pytest.MonkeyPatch) -> None:
    """A validator's or parser's message quotes the model's answer, which quotes the user: none of it is logged."""
    spy = _LoggerSpy()
    monkeypatch.setattr(memory_slots, "logger", spy)

    async def leaky(messages: list[BaseMessage], config: RunnableConfig) -> SlotExtraction:
        return SlotExtraction.model_validate({"slot": "residence", "value": "SECRET-PLACE"})  # fields missing

    assert await LLMSlotClassifier(leaky).classify("I moved to SECRET-PLACE", []) == MULTI
    assert spy.calls == [
        ("warning", "memory_slot_classification_failed", {"args": (), "error_type": "ValidationError"})
    ]
    # no traceback-carrying call, and the validation error itself does not echo the input
    with pytest.raises(ValueError) as error:
        SlotExtraction.model_validate({"slot": "residence", "value": "SECRET-PLACE"})
    assert "SECRET-PLACE" not in str(error.value)


async def test_the_classifier_never_falls_back_to_a_model_it_was_not_evaluated_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One model, no substitution: an untested model must not decide that a past fact is current."""
    import app.services.memory_slots as memory_slots

    seen: list[str | None] = []

    async def only_this_model(messages: list[BaseMessage], config: RunnableConfig) -> SlotExtraction:
        seen.append(memory_slots.classifier_model())
        raise RuntimeError("provider_error")

    classifier = LLMSlotClassifier(only_this_model)
    assert await classifier.classify("I live in Paris", []) == MULTI
    assert seen == [memory_slots.classifier_model()]

    # and the service is asked for exactly one model: `fallback=False` is what makes the second call impossible
    captured: dict[str, object] = {}

    async def record_call(messages: list[BaseMessage], **kwargs: object) -> SlotExtraction:
        captured.update(kwargs)
        return SlotExtraction(slot="none", temporal_status="other", subject_is_speaker=False, value="", confidence=1.0)

    monkeypatch.setattr(memory_slots.llm_service, "call", record_call)
    await memory_slots.llm_service_extract([], {})
    assert captured["fallback"] is False
    assert captured["model_name"] == memory_slots.classifier_model()


def test_only_llm_enables_the_classifier(monkeypatch: pytest.MonkeyPatch) -> None:
    """A typo, `false` or `0` must disable the classifier; an unrecognized setting never switches on the risky side."""
    import app.services.memory_slots as memory_slots

    for value, expected_null in (("llm", False), ("off", True), ("false", True), ("0", True), ("lmm", True)):
        monkeypatch.setattr(memory_slots.settings, "MEMORY_SLOT_CLASSIFIER", value)
        monkeypatch.setattr(memory_slots.settings, "MEMORY_SLOT_CLASSIFIER_MODEL", "")
        monkeypatch.setattr(memory_slots, "classifier_model", lambda: "gpt-5.6-luna")
        classifier = memory_slots.configured_classifier()
        assert isinstance(classifier, NullSlotClassifier) is expected_null, value


def test_an_unknown_classifier_model_disables_it(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.services.memory_slots as memory_slots

    monkeypatch.setattr(memory_slots.settings, "MEMORY_SLOT_CLASSIFIER", "llm")
    monkeypatch.setattr(memory_slots, "classifier_model", lambda: "no-such-model")
    monkeypatch.setattr(memory_slots.LLMRegistry, "get_all_names", classmethod(lambda cls: ["gpt-5.6-luna"]))
    assert isinstance(memory_slots.configured_classifier(), NullSlotClassifier)

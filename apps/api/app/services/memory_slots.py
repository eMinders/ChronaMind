"""Language-independent single-valued slot classification for the app's fast-lane writes (``V2-D115``, ``V2-D121``).

A user message becomes an engine claim through ``assert``, and the engine only supersedes a claim that is
``cardinality="single"`` *and* keyed by a ``semantic_slot``. So the app may only call a message single-valued when it
can also name the slot, and it must be right when it does: a false "single" silently retires a true belief, while a
false "multi" only leaves an old belief standing. That asymmetry decides the whole design.

**Semantic understanding, then language-independent checks.** The understanding is done by a language model through
structured output (:class:`SlotExtraction`): it reads the message *in whatever language or mix of languages it is
written* and reports which slot it states, whether it states the speaker's *current* value, and the value as written.
No keyword, verb list or grammar for any language lives in this module. The model's answer is then accepted only if
every check in :func:`decide` passes, and none of those checks depends on a language either:

* the slot is in the closed vocabulary (:data:`SLOT_VOCABULARY`);
* the statement is about the speaker's *current* state: a past fact ("I lived in Berlin in 2010"), a plan, a
  hypothetical, a negation or a question is never single-valued;
* the value is **grounded**: it has at least two letters or digits and occurs verbatim in the message after Unicode
  normalization (NFKC, case folding, combining marks removed), so a translated, paraphrased or invented value is
  refused. There is no word-boundary rule: it would break Arabic, where a preposition attaches to the name (ببرلين),
  and scripts written without spaces;
* the model's own confidence clears :data:`MIN_CONFIDENCE`.

**One model, never a fallback.** The classification runs against the model this deployment configured and no other:
the app's LLM service normally walks the whole registry after a provider error, which would let an untested model -
a small local one, a free tier - decide that a past fact is current. A classifier whose answer retires a user's true
belief is not a place for a silent substitution, so ``llm_service.call`` is asked with ``fallback=False`` and a
failure is ``multi``.

**Failure is the safe side.** No model configured, a timeout, a refusal, an invalid answer or any exception gives
``("multi", None)``: the claim is still recorded, it just does not supersede anything.

**A question is not a claim** (#320). The same answer says whether the message only *asks* something
(``temporal_status == "question"``): such a message is :data:`QUESTION`, and the caller records it as conversation but
asserts nothing, so "Where do I live?" never becomes a known fact. The decision needs no second model call, and it
errs the same safe way: only a confident ``question`` answer withholds the claim; every failure still asserts ``multi``,
so a statement is never dropped.

The deterministic decision rules are pinned by ``tests/test_memory_slots.py``; the model's understanding of Arabic,
English, mixed-language messages, corrections and historical facts is measured against a real model by
``tests/live/test_memory_slots_live.py``.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Awaitable, Callable, Sequence
from typing import Literal, NamedTuple, Protocol

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables.config import RunnableConfig
from pydantic import BaseModel, ConfigDict, Field
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.core.config import settings
from app.core.logging import logger
from app.core.observability import langfuse_callback_handler
from app.services.llm import LLMRegistry, llm_service

type Cardinality = Literal["single", "multi"]

#: Where the user lives now.
RESIDENCE = "residence"
#: Who the user works for now.
EMPLOYER = "employer"
#: What the user is called.
NAME = "name"

#: Bounded product slots this module can emit. The preference namespace is deliberately separate from the engine's
#: other semantic slots, so a feedback or caption claim cannot supersede an unrelated app claim.
PREFERENCE_SLOTS = {
    "feedback_format": "app_preference_feedback_format",
    "caption_language": "app_preference_caption_language",
}
#: Slots recognized by the default classifier.
SLOT_VOCABULARY: frozenset[str] = frozenset({RESIDENCE, EMPLOYER, NAME})

#: The lowest self-reported confidence accepted. A soft extra gate: the hard ones are tense, subject and grounding.
MIN_CONFIDENCE = 0.8
#: How many preceding messages are shown as context (so "No, Paris." after "Do you still live in Berlin?" is readable).
CONTEXT_MESSAGES = 4
#: The fewest letters or digits a grounded value may have: a one-character value matches almost any message.
MIN_VALUE_CHARS = 2
#: The longest message classified. A long message is narrative, not a slot update, and is never single-valued.
MAX_MESSAGE_CHARS = 1000


class SlotClassification(NamedTuple):
    """``("single", slot)`` for a clear speaker-wide update, otherwise ``("multi", None)``.

    A false ``claim`` keeps the verbatim episode alone. An accepted preference uses the user's complete statement
    as evidence. The replay cache retains only this decision.
    """

    cardinality: Cardinality
    semantic_slot: str | None
    claim: bool = True
    assertion_mode: Literal["hypothetical"] | None = None
    preference: bool = False


MULTI = SlotClassification("multi", None)
EPISODE_ONLY = SlotClassification("multi", None, claim=False)
#: A question is one reason to keep only the verbatim episode (#320).
QUESTION = EPISODE_ONLY


class SlotExtraction(BaseModel):
    """What the model reports about one message. Every field is checked by :func:`decide` before it is trusted.

    ``hide_input_in_errors``: a validation error must not carry the model's answer (which quotes the user's message)
    into a log line.
    """

    model_config = ConfigDict(hide_input_in_errors=True)

    slot: Literal["residence", "employer", "name", "none"] = Field(
        description="Which personal attribute of the speaker the message states, or 'none'."
    )
    temporal_status: Literal["current", "past", "future", "hypothetical", "negated", "question", "other"] = Field(
        description=(
            "'current' only if the message asserts the speaker's value as true now (including a correction or a "
            "completed move). 'past' for a former value, 'future' for a plan, 'negated' for a denial without a new "
            "value, 'question' for a message that only asks and states nothing about the speaker, 'hypothetical' for "
            "a wish or condition, 'other' otherwise."
        )
    )
    subject_is_speaker: bool = Field(description="True only if the attribute belongs to the speaker themself.")
    value: str = Field(
        description=(
            "The value exactly as written in the message, copied character for character in its original script and "
            "language (never translated or normalized). Empty when slot is 'none'."
        )
    )
    confidence: float = Field(ge=0.0, le=1.0, description="How certain you are, from 0 to 1.")


class PreferenceSlotExtraction(SlotExtraction):
    """Opt-in schema for the two app-owned preference slots."""

    preference_slot: Literal["feedback_format", "caption_language", "none"] = Field(
        description="The preference discussed, including when qualified. For a preference set slot='none'."
    )
    preference_value: str = Field(description="Exact words for the selected format or language. Otherwise empty.")
    scope: Literal["standing", "temporary", "contextual", "uncertain", "hypothetical", "mixed", "other"] = Field(
        description="'standing' means an explicit speaker-wide default. Qualifiers use the other values.",
    )
    supporting_clause: str = Field(
        description="Copy the complete preference statement with its qualifiers. Otherwise empty."
    )
    default_cue: str = Field(description="Copy the words expressing the speaker's standing choice. Otherwise empty.")
    limiting_context: str = Field(
        description="Copy any restriction on where, when, for whom or for which content this applies. Otherwise empty."
    )


class LiteralPreference(BaseModel):
    """The four fields used to admit or withhold a literal-v2 preference."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    slot: Literal["feedback_format", "caption_language"]
    owner: Literal["speaker", "other", "unclear"]
    scope: Literal["standing", "temporary", "contextual", "uncertain", "hypothetical", "mixed", "other"]
    value: str = Field(description="Copy the newly selected format or language literally from the current user turn.")


class PersonalAttribute(SlotExtraction):
    """The other literal-v2 branch accepts exactly the original personal-attribute fields."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class LiteralSlotExtraction(BaseModel):
    """Select one proposal by its slot. The two branches accept disjoint slot names and field sets."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    proposal: LiteralPreference | PersonalAttribute


SYSTEM_PROMPT = """You label one chat message from a user to an assistant.
The message may be written in any language, in any script, or in a mix of languages. Understand its meaning; do not
rely on particular words.

Decide whether the message states one of these attributes of the SPEAKER, and whether it is their CURRENT value:
- residence: the city, region or country where the speaker lives now
- employer: the organisation the speaker works for now
- name: the speaker's own name

Rules:
- slot is 'none' if the message states none of them, states several values for one attribute, or is about someone
  else (then subject_is_speaker is false).
- slot is 'none' if the message states anything *besides* that one attribute. A claim is stored as the whole message,
  so labelling "I live in Cairo and I work at Siemens" as a residence update would retire the employer fact the next
  time the user moves. One message, one attribute, or 'none'.
- temporal_status is 'current' only when the message asserts the value as true now. A correction ("no, I meant Paris")
  or a completed move ("I moved to Paris") is current. A former value ("I lived in Berlin in 2010"), a plan
  ("I will move to Rome"), a wish, a condition, a denial without a new value, and a question are not current.
- temporal_status is 'question' whenever the message only asks something and states nothing about the speaker, whatever
  the slot (it may be 'none'): "Where do I live?", "Do you remember my name?". A message that states something and
  also asks ("I moved to Paris, did you know?") is not a question: label what it states.
- value is copied exactly from the message, in its original language and script. Never translate it.
Earlier messages are context only: the value must come from the message being labelled."""

_TEMPORAL_INSTRUCTIONS = """
A value that applies only to a particular occasion or temporary arrangement is 'other', even if true today. Preserve
its qualification. Use 'current' for a stated change to the speaker's standing value. A wish or condition stays
'hypothetical'. Judge the scope from the speaker's words in context, in the original language."""

_PREFERENCE_INSTRUCTIONS = """
Independently identify whether this message concerns the format of feedback the speaker receives (feedback_format) or
which language their captions/subtitles use (caption_language). Use preference_slot even for limited or unclear claims.
For a message about neither, use preference_slot='none', scope='other', and empty strings for the preference fields.
The original slot and value fields still describe residence, employer and name only. Never select one for a mixed turn.
For a preference, copy the new value and the complete supporting statement, including every qualification, literally
from the current user message. A speaker may explicitly change their general default, including returning to an old
value. Mark such a change 'standing' and 'current' only if the user's statement independently supports the new choice.
Check what the preference applies to. A recurring preference for a project, activity, audience, series, genre, language
class, or particular kind of feedback is 'contextual' even if described as the usual or default choice in that setting.
A single occasion is 'temporary'. A condition, speculation, wish, quotation, someone else's claim, suggestion from the
assistant, or multiple independent claims cannot establish a standing choice. Mark mixed claims 'mixed'. Earlier
messages may reveal a restriction but cannot supply the value, establish ownership, or broaden the scope. Copy the
standing-choice cue and any limiting context separately. Return original-language words in every quote field."""


_LITERAL_V2_PROMPT = """Classify the current user turn in its own language. Choose exactly one proposal.

If the turn discusses the format of feedback or the language of captions/subtitles, choose feedback_format or
caption_language even for exceptions, questions, or someone else's preference. Report whose choice it is (owner), its
scope, and its literal value. The application already has the full supporting turn. Copy only the new choice, exactly
as the user wrote it. Use an empty value if the current user turn supplies none.

Use owner='speaker', scope='standing' when this turn explicitly states or adopts the speaker's general default.
A clear change of mind replaces the prior default, including a return to an old choice. A reference to the old value
in the same correction is compatible with one clear new choice. A choice limited to one occasion is 'temporary'.
A recurring choice limited to a project, audience, task, genre, series or other setting is 'contextual', even if it is
the default within that setting. Use 'uncertain' or 'hypothetical' for tentative or conditional choices, 'mixed' for
independent claims or competing choices and 'other' for questions, quotations and unclear scope. A suggestion in chat
history cannot provide the speaker's ownership, value or general default. History can reveal a narrower context.

For all other turns choose a personal attribute or none. Apply the rules below only to this personal-attribute branch.
"""


def _literal_preference_decision(message: str, proposal: LiteralPreference) -> SlotClassification:
    """The current user supplied the evidence. Keep the complete statement, including every qualification."""
    statement = message.strip()
    value = proposal.value.strip()
    if (
        proposal.owner != "speaker"
        or proposal.scope != "standing"
        or not any(char.isalnum() for char in value)
        or value not in statement
        or _strip_edges(statement) == _strip_edges(value)
        or len(statement) > 512  # public assert's source_span limit
    ):
        return EPISODE_ONLY
    return SlotClassification("single", PREFERENCE_SLOTS[proposal.slot], preference=True)


def configured_preference_profile() -> str | None:
    """Both switches must select a supported capture profile."""
    profile = settings.MEMORY_SLOT_PREFERENCE_PROFILE
    if settings.MEMORY_SLOT_PREFERENCE_CAPTURE and profile in ("literal-v1", "literal-v2"):
        return profile
    return None


def _comparable(text: str) -> str:
    """NFKC, case-folded, combining marks removed and whitespace collapsed: one spelling per string, in any script."""
    decomposed = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text).casefold())
    stripped = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(unicodedata.normalize("NFC", stripped).split())


def _strip_edges(value: str) -> str:
    """Drop surrounding punctuation and symbols (any script) that a model may carry over from the sentence."""
    start, end = 0, len(value)
    while start < end and unicodedata.category(value[start])[0] in "PSZ":
        start += 1
    while end > start and unicodedata.category(value[end - 1])[0] in "PSZ":
        end -= 1
    return value[start:end]


def is_grounded(value: str, message: str) -> bool:
    """Whether ``value`` occurs verbatim in ``message`` once both are normalized the same way."""
    needle = _comparable(_strip_edges(value))
    if sum(1 for char in needle if char.isalnum()) < MIN_VALUE_CHARS:
        return False
    return needle in _comparable(message)


def _preference_decision(message: str, extraction: PreferenceSlotExtraction) -> SlotClassification:
    """A default needs a self-contained literal statement. Never crop away a qualifier or conjoin other claims."""
    clause = extraction.supporting_clause.strip()
    value = extraction.preference_value.strip()
    cue = extraction.default_cue.strip()
    if (
        extraction.slot != "none"
        or extraction.scope != "standing"
        or extraction.limiting_context.strip()
        or extraction.temporal_status != "current"
        or not extraction.subject_is_speaker
        or extraction.confidence < MIN_CONFIDENCE
        or not clause
        or len(message.strip()) > 512  # public assert's source_span limit
        or not any(char.isalnum() for char in value)
        or not any(char.isalnum() for char in cue)
        or cue in value
        or cue not in clause
        or value not in clause
    ):
        return EPISODE_ONLY
    statement = message.strip()
    # An omitted prefix or suffix could change the speaker or scope. Allow a model to omit final punctuation.
    if not statement.startswith(clause) or statement[len(clause) :].strip(".!。！"):
        return EPISODE_ONLY
    return SlotClassification("single", PREFERENCE_SLOTS[extraction.preference_slot], preference=True)


def decide(
    message: str, extraction: SlotExtraction, *, temporal_routing: bool = False, preference_capture: bool = False
) -> SlotClassification:
    """Accept the model's extraction as a single-valued slot update only when every language-independent check passes.

    A confident ``question`` answer is :data:`QUESTION` (not a claim). Below :data:`MIN_CONFIDENCE` it is ``multi``:
    withholding a claim is the direction that could lose a statement, so it needs the same confidence as a supersession.
    """
    if preference_capture and isinstance(extraction, PreferenceSlotExtraction):
        if extraction.preference_slot != "none":
            return _preference_decision(message, extraction)
        if extraction.scope == "mixed":
            return EPISODE_ONLY
    if extraction.temporal_status == "question":
        return QUESTION if extraction.confidence >= MIN_CONFIDENCE else MULTI
    if extraction.slot not in SLOT_VOCABULARY:
        return MULTI
    if not extraction.subject_is_speaker or extraction.confidence < MIN_CONFIDENCE:
        return MULTI
    if not is_grounded(extraction.value, message):
        return MULTI
    if extraction.temporal_status == "current":
        return SlotClassification("single", extraction.slot)
    if temporal_routing and extraction.temporal_status == "hypothetical":
        return SlotClassification("multi", None, assertion_mode="hypothetical")
    return MULTI


class SlotClassifier(Protocol):
    """Classifies the newest user message, with the messages before it as context."""

    async def classify(self, message: str, context: Sequence[str]) -> SlotClassification:
        """``("single", slot)``, ``("multi", None)`` or :data:`QUESTION`; never raises."""
        ...


class NullSlotClassifier:
    """No semantic classifier configured: every message is multi-valued (the safe side)."""

    async def classify(self, message: str, context: Sequence[str]) -> SlotClassification:
        """Always ``("multi", None)``."""
        del message, context
        return MULTI


#: ``(messages, config) -> SlotExtraction``: one structured-output model call. Injected so a test can drive the
#: decision path with a recorded answer and the live evaluation with any OpenAI-compatible endpoint.
type Extract = Callable[[list[BaseMessage], RunnableConfig], Awaitable[SlotExtraction | LiteralSlotExtraction]]


def build_messages(
    message: str,
    context: Sequence[str],
    *,
    temporal_routing: bool = False,
    preference_capture: bool = False,
    preference_profile: str = "literal-v1",
) -> list[BaseMessage]:
    """The model input: the instructions, then the recent context, then the message being labelled."""
    recent = [line for line in context if line.strip()][-CONTEXT_MESSAGES:]
    context_block = "\n".join(f"- {line[:MAX_MESSAGE_CHARS]}" for line in recent) or "(none)"
    instructions = SYSTEM_PROMPT + (_TEMPORAL_INSTRUCTIONS if temporal_routing else "")
    if preference_capture and preference_profile == "literal-v2":
        instructions = _LITERAL_V2_PROMPT + instructions
    elif preference_capture and preference_profile == "literal-v1":
        instructions += _PREFERENCE_INSTRUCTIONS
    return [
        SystemMessage(content=instructions),
        HumanMessage(content=f"Earlier messages (context only):\n{context_block}\n\nMessage to label:\n{message}"),
    ]


class LLMSlotClassifier:
    """The semantic classifier: one structured-output model call, then :func:`decide`. Fails closed to ``MULTI``."""

    def __init__(self, extract: Extract) -> None:
        """``extract`` performs the model call; see :data:`Extract`."""
        self._extract = extract

    async def classify(self, message: str, context: Sequence[str]) -> SlotClassification:
        """Classify ``message``. Any failure, of the model or of a check, is ``("multi", None)``."""
        if not message.strip() or len(message) > MAX_MESSAGE_CHARS:
            return MULTI
        callbacks: list[BaseCallbackHandler] = [langfuse_callback_handler] if settings.LANGFUSE_TRACING_ENABLED else []
        config: RunnableConfig = {"callbacks": callbacks, "run_name": "memory_slot_classification"}
        temporal_routing = settings.MEMORY_SLOT_TEMPORAL_ROUTING
        profile = configured_preference_profile()
        messages = build_messages(
            message,
            context,
            temporal_routing=temporal_routing,
            preference_capture=profile is not None,
            preference_profile=profile or "literal-v1",
        )
        extraction: SlotExtraction | LiteralSlotExtraction | None = None
        try:
            # a malformed structured answer (a ValueError, pydantic's ValidationError included) is asked once more;
            # transport errors are already retried by the LLM service
            async for attempt in AsyncRetrying(
                retry=retry_if_exception_type(ValueError),
                stop=stop_after_attempt(2),
                wait=wait_exponential(multiplier=0.5, min=0.5, max=2),
                reraise=True,
            ):
                with attempt:
                    extraction = await self._extract(messages, config)
        except Exception as error:  # noqa: BLE001 - a failed classification must never lose the claim; multi is safe
            # `warning` with the type only, not `exception`: a parser's or validator's message quotes the model's answer,
            # which quotes the user's message, and a traceback would carry it into the log (V2-D121 item 4)
            logger.warning("memory_slot_classification_failed", error_type=type(error).__name__)
            return MULTI
        if extraction is None:  # unreachable: the retry either assigned it or re-raised
            return MULTI
        proposal = extraction.proposal if isinstance(extraction, LiteralSlotExtraction) else extraction
        if isinstance(proposal, LiteralPreference):
            classification = (
                _literal_preference_decision(message, proposal) if profile == "literal-v2" else EPISODE_ONLY
            )
            status = proposal.scope
        else:
            classification = decide(
                message, proposal, temporal_routing=temporal_routing, preference_capture=profile == "literal-v1"
            )
            status = proposal.temporal_status
        # content-free: the slot and the outcome, never the message or the value
        logger.info(
            "memory_slot_classified",
            proposed_slot=proposal.slot,
            temporal_status=status,
            cardinality=classification.cardinality,
            claim=classification.claim,
        )
        return classification


def classifier_model() -> str:
    """The one model this classifier may use: the configured name, or the app's default model."""
    return settings.MEMORY_SLOT_CLASSIFIER_MODEL or settings.DEFAULT_LLM_MODEL


def llm_service_extract(
    messages: list[BaseMessage], config: RunnableConfig
) -> Awaitable[SlotExtraction | LiteralSlotExtraction]:
    """The production :data:`Extract`: one configured model and the selected schema."""
    profile = configured_preference_profile()
    response_format: type[SlotExtraction | LiteralSlotExtraction] = SlotExtraction
    if profile == "literal-v1":
        response_format = PreferenceSlotExtraction
    elif profile == "literal-v2":
        response_format = LiteralSlotExtraction
    return llm_service.call(
        messages,
        model_name=classifier_model(),
        response_format=response_format,
        config=config,
        fallback=False,
        temperature=0,
    )


def configured_classifier() -> SlotClassifier:
    """The classifier the settings select: the semantic one unless ``MEMORY_SLOT_CLASSIFIER`` says ``off``.

    Only ``llm`` and ``off`` are understood. Any other value (a typo, ``false``, ``0``) turns the classifier **off**:
    an unrecognized setting must never be the one that enables the risky direction.
    """
    selected = (settings.MEMORY_SLOT_CLASSIFIER or "").strip().lower()
    if selected != "llm":
        if selected != "off":
            logger.warning("memory_slot_classifier_setting_unknown", setting=selected or "(empty)")
        return NullSlotClassifier()
    model = classifier_model()
    if model not in LLMRegistry.get_all_names():
        # said once at start-up, rather than one failed model call per turn that records every claim multi
        logger.warning("memory_slot_classifier_model_unknown", model=model)
        return NullSlotClassifier()
    return LLMSlotClassifier(llm_service_extract)

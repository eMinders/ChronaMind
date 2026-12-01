"""Typed recurring relation and its deterministic grounded interpretations."""

import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class RelationPredicate(BaseModel):
    """A natural-language condition and falsifiable outcome proposed together."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, str_strip_whitespace=True)
    context: str = Field(min_length=1, max_length=512)
    outcome: str = Field(min_length=1, max_length=512)

    @property
    def statement(self) -> str:
        """Store both clauses unambiguously in the ordinary deletion-governed artifact."""
        return self.model_dump_json()

    def observation(self, text: str) -> Literal["support", "counter", "undetermined"] | None:
        """Interpret one complete, explicit observation without relying on a model label.

        The clauses remain exact after Unicode NFC and whitespace normalization. The accepted sentence frames cover
        English, Arabic, and mixed-script conjunctions, plus inverted English framing. A quoted, hedged, or merely
        related sentence does not match any frame and therefore cannot become evidence.
        """
        if any(char in self.context + self.outcome for char in '?!;:\n\r"'):
            return None
        context = _normalize(self.context)
        outcome = _normalize(self.outcome)
        text = _normalize(text).replace("،", ",")
        if not context or not outcome or outcome in {"the outcome was unclear", "it is false that " + outcome}:
            return None
        context_pattern = re.escape(context)
        outcome_pattern = re.escape(outcome)
        positive = (
            rf"when {context_pattern}, {outcome_pattern}[.]?",
            rf"if {context_pattern}, (?:then )?{outcome_pattern}[.]?",
            rf"whenever {context_pattern}, {outcome_pattern}[.]?",
            rf"{outcome_pattern} when {context_pattern}[.]?",
            rf"{outcome_pattern} whenever {context_pattern}[.]?",
            rf"{outcome_pattern} if {context_pattern}[.]?",
            rf"when {context_pattern} leads to {outcome_pattern}[.]?",
            rf"when {context_pattern}, {outcome_pattern}[.]?",
            rf"عندما {context_pattern}, {outcome_pattern}[.]?",
            rf"إذا {context_pattern}, (?:فـ|ف)\s*{outcome_pattern}[.]?",
            rf"كلما {context_pattern}, {outcome_pattern}[.]?",
        )
        negative = (
            rf"when {context_pattern}, it is false that {outcome_pattern}[.]?",
            rf"if {context_pattern}, (?:then )?it is false that {outcome_pattern}[.]?",
            rf"it is false that {outcome_pattern} when {context_pattern}[.]?",
            rf"when {context_pattern}, (?:i do not|i don't) {re.escape(outcome.removeprefix('i '))}[.]?",
            rf"عندما {context_pattern}،? ليس صحيحًا أن {outcome_pattern}[.]?",
            rf"إذا {context_pattern}،? ليس صحيحًا أن {outcome_pattern}[.]?",
        )
        uncertain = (
            rf"when {context_pattern}, the outcome was unclear[.]?",
            rf"if {context_pattern}, (?:then )?the outcome was unclear[.]?",
            rf"عندما {context_pattern}،? النتيجة غير واضحة[.]?",
            rf"if {context_pattern}, i cannot tell whether {outcome_pattern}[.]?",
        )
        if any(re.fullmatch(pattern, text) for pattern in positive):
            return "support"
        if any(re.fullmatch(pattern, text) for pattern in negative):
            return "counter"
        if any(re.fullmatch(pattern, text) for pattern in uncertain):
            return "undetermined"
        return None


def _normalize(value: str) -> str:
    """Normalize presentation only, preserving case distinctions and Arabic diacritics."""
    return " ".join(unicodedata.normalize("NFC", value).strip().split()).casefold()

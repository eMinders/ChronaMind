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

    def observation(
        self, text: str, *, other_context: bool = False
    ) -> Literal["support", "counter", "undetermined"] | None:
        """Interpret one complete, explicit observation without relying on a model label.

        The clauses remain exact after Unicode NFC and whitespace normalization. The accepted sentence frames cover
        English, Arabic, and mixed-script conjunctions, plus inverted English framing. A quoted, hedged, or merely
        related sentence does not match any frame and therefore cannot become evidence. For a reference control,
        ``other_context`` requires the same outcome vocabulary in a different explicit condition.
        """
        if any(char in self.context + self.outcome for char in ',.،?!؟;؛:\n\r"'):
            return None
        context = _normalize(self.context)
        outcome = _normalize(self.outcome)
        text = _normalize(text).replace("،", ",")
        if outcome in {"the outcome was unclear", "النتيجة غير واضحة"} or outcome.startswith(
            ("it is false that ", "ليس صحيحًا أن ")
        ):
            return None
        context_pattern = r'(?P<condition>[^,.،?!؟;؛:"\n\r]{1,512})' if other_context else re.escape(context)
        outcome_pattern = re.escape(outcome)
        positive = (
            rf"when {context_pattern}, {outcome_pattern}[.]?",
            rf"if {context_pattern}, (?:then )?{outcome_pattern}[.]?",
            rf"whenever {context_pattern}, {outcome_pattern}[.]?",
            rf"{outcome_pattern} when {context_pattern}[.]?",
            rf"{outcome_pattern} whenever {context_pattern}[.]?",
            rf"{outcome_pattern} if {context_pattern}[.]?",
            rf"when {context_pattern} leads to {outcome_pattern}[.]?",
            rf"عندما {context_pattern}, {outcome_pattern}[.]?",
            rf"إذا {context_pattern}, (?:فـ|ف)\s*{outcome_pattern}[.]?",
            rf"كلما {context_pattern}, {outcome_pattern}[.]?",
        )
        negative = (
            rf"when {context_pattern}, it is false that {outcome_pattern}[.]?",
            rf"if {context_pattern}, (?:then )?it is false that {outcome_pattern}[.]?",
            rf"it is false that {outcome_pattern} when {context_pattern}[.]?",
            rf"when {context_pattern}, (?:i do not|i don't) {re.escape(outcome.removeprefix('i '))}[.]?",
            rf"عندما {context_pattern}, ليس صحيحًا أن {outcome_pattern}[.]?",
            rf"إذا {context_pattern}, ليس صحيحًا أن {outcome_pattern}[.]?",
        )
        uncertain = (
            rf"when {context_pattern}, the outcome was unclear[.]?",
            rf"if {context_pattern}, (?:then )?the outcome was unclear[.]?",
            rf"عندما {context_pattern}, النتيجة غير واضحة[.]?",
            rf"if {context_pattern}, i cannot tell whether {outcome_pattern}[.]?",
        )

        def matches(pattern: str) -> bool:
            match = re.fullmatch(pattern, text)
            if match is None or not other_context:
                return match is not None
            condition = match["condition"]
            return condition == condition.strip() and condition != context

        if any(matches(pattern) for pattern in positive):
            return "support"
        if any(matches(pattern) for pattern in negative):
            return "counter"
        if any(matches(pattern) for pattern in uncertain):
            return "undetermined"
        return None


def _normalize(value: str) -> str:
    """Normalize presentation only, folding case while preserving Arabic diacritics."""
    return " ".join(unicodedata.normalize("NFC", value).strip().split()).casefold()

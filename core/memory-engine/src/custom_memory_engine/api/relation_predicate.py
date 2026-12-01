"""Typed recurring relation and its reversible representation in an inferred statement."""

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
        """Interpret complete explicit observations. A quotation or a partial match cannot count."""
        if any(char in self.context + self.outcome for char in ',.?!;:\n\r"'):
            return None
        if self.outcome == "the outcome was unclear" or self.outcome.startswith("it is false that "):
            return None
        prefix = f"When {self.context}, "
        if text == prefix + self.outcome + ".":
            return "support"
        if text == prefix + "it is false that " + self.outcome + ".":
            return "counter"
        if text == prefix + "the outcome was unclear.":
            return "undetermined"
        return None

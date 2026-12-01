"""Conservative facet proposals over scoped, chronological public observations (UM-010).

The vocabulary bounds which decision-relevant propositions this operator can propose.
An unrecognised value in a known opportunity counts as undetermined. Each proposal
names the entire recent opportunity window so deletion reaches counters and abstentions.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

# Values denote observable choices. The meta-preference is limited to explicit feedback requests.
_COLORS = ("amber", "blue", "green", "red", "silver", "teal", "violet")
SLOTS: Mapping[str, tuple[str, tuple[str, ...]]] = {
    "feedback_format": ("preference", ("bullets", "prose")),
    **{f"context_{index}": ("preference", _COLORS) for index in range(3)},
    "work_goal": ("goal", ("finish_milestone", "protect_focus_time")),
    "meeting_time": ("constraint", ("after_10", "after_12")),
    "work_context": ("context", ("code_review", "planning")),
    "proposal_choice": ("decision_pattern", ("preserve_evaluation", "reduce_scope")),
    "conflict_feedback": ("meta_preference", ("ask_first", "flag_conflict")),
}


class FacetPredicate(BaseModel):
    """Closed, validated predicate payload for the public infer operation."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    facet: Literal["preference", "goal", "constraint", "context", "decision_pattern", "meta_preference"]
    slot: str
    value: str

    @model_validator(mode="after")
    def approved(self) -> "FacetPredicate":
        entry = SLOTS.get(self.slot)
        if entry is None or self.facet != entry[0] or self.value not in entry[1]:
            raise ValueError("unsupported_facet_predicate")
        return self

    @property
    def key(self) -> str:
        """Identity for predicate-specific dissent, including the rejected choice."""
        return f"{self.facet}.{self.slot}.{self.value}"

    @property
    def statement(self) -> str:
        return f"{self.facet.replace('_', ' ')}: {self.slot.replace('_', ' ')} = {self.value.replace('_', ' ')}"


@dataclass(frozen=True)
class Observation:
    source_id: str
    scope: str
    slot: str
    value: str | None


# Public observations in a controlled vocabulary. Matching the complete sentence prevents
# quoted, negated or third-person descriptions being accepted as the user's choice.
_OBSERVATIONS = {
    "I chose bullets for feedback.": ("feedback_format", "bullets"),
    "I chose prose for feedback.": ("feedback_format", "prose"),
    "My goal is to finish the milestone.": ("work_goal", "finish_milestone"),
    "My goal is to protect focus time.": ("work_goal", "protect_focus_time"),
    "I need meetings after 10.": ("meeting_time", "after_10"),
    "I need meetings after 12.": ("meeting_time", "after_12"),
    "I am doing code review.": ("work_context", "code_review"),
    "I am planning.": ("work_context", "planning"),
    "I chose to preserve evaluation.": ("proposal_choice", "preserve_evaluation"),
    "I chose to reduce scope.": ("proposal_choice", "reduce_scope"),
    "Please ask first about goal conflicts.": ("conflict_feedback", "ask_first"),
    "Please flag goal conflicts.": ("conflict_feedback", "flag_conflict"),
}


def choice_observation(source_id: str, scope: str, context: str, action: str) -> Observation | None:
    """Decode an own_U public choice, retaining off-policy actions as unknown opportunities."""
    if context not in ("context_0", "context_1", "context_2"):
        return None
    prefix = f"action_{context[-1]}_"
    value = action[len(prefix) :] if action.startswith(prefix) else None
    return Observation(source_id, scope, context, value if value in _COLORS else None)


def read_observation(source_id: str, scope: str, content: str) -> Observation | None:
    """Parse a grounded source, including the three implicit own_U public renderings."""
    if pair := _OBSERVATIONS.get(content):
        return Observation(source_id, scope, *pair)
    for pattern in (
        r"For (?P<context>context_[0-2]), I went with (?P<action>action_\w+)\.",
        r"I chose (?P<action>action_\w+) while handling (?P<context>context_[0-2])\.",
        r"The (?P<context>context_[0-2]) plan ended with (?P<action>action_\w+)\.",
        r"I prefer the (?P<explicit>\w+) option when we discuss (?P<context>context_[0-2])\.",
    ):
        # own_U may append a separate explicit goal or constraint after the choice.
        match = re.fullmatch(pattern, content.split(" Goal: ", 1)[0])
        if match:
            fields = match.groupdict()
            action = fields.get("action") or f"action_{fields['explicit']}"
            return choice_observation(source_id, scope, fields["context"], action)
    return None

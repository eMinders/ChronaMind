"""Typed envelopes for linguistic variants."""

from typing import Literal

from pydantic import Field

from evaluation.harness.models import EvaluationCase, Record
from research.benchmarks.own_U.generator import UserEvent

Register = Literal["conversational", "formal", "concise", "arabic", "code_switched"]
REGISTER_NAMES: tuple[Register, ...] = ("conversational", "formal", "concise", "arabic", "code_switched")


class RenderedPScenario(Record):
    """A public own_P replay case with its source scenario identity retained."""

    suite_id: Literal["P"] = "P"
    split: Literal["dev"] = "dev"
    scenario_id: str = Field(min_length=1)
    render_register: Register
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    case: EvaluationCase


class RenderedUScenario(Record):
    """A public own_U event stream with no latent labels or oracle fields."""

    suite_id: Literal["U"] = "U"
    split: Literal["dev"] = "dev"
    scenario_id: str = Field(min_length=1)
    render_register: Register
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    events: tuple[UserEvent, ...] = Field(min_length=1)

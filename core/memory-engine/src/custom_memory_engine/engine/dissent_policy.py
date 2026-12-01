"""Pure sticky-dissent policy primitives.

The database remains the durable source of truth. These functions define the key,
cycle bound, and experiment switch shared by scheduler and test code.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

DISSENT_CYCLES = 7
DissentMode = Literal["sticky", "nosticky"]


@dataclass(frozen=True, slots=True)
class ConstraintKey:
    scope_path: str
    predicate_key: str
    method_family: str

    def __post_init__(self) -> None:
        fields = (self.scope_path, self.predicate_key, self.method_family)
        if not all(isinstance(value, str) and value.strip() for value in fields):
            raise ValueError("constraint_key_fields_required")


def suppresses(key: ConstraintKey, active: frozenset[ConstraintKey], *, mode: DissentMode = "sticky") -> bool:
    """Whether a proposal is blocked by an active user dissent."""
    if mode not in ("sticky", "nosticky"):
        raise ValueError("dissent_mode_invalid")
    return mode == "sticky" and key in active


def cycle_is_within_sticky_window(cycle: int) -> bool:
    if isinstance(cycle, bool) or not isinstance(cycle, int) or cycle < 1:
        raise ValueError("cycle_must_be_positive")
    return cycle <= DISSENT_CYCLES


__all__ = ["ConstraintKey", "DISSENT_CYCLES", "DissentMode", "cycle_is_within_sticky_window", "suppresses"]

"""Pure user-model facet policy primitives for W5.

Facets remain tags on general artifacts. This module owns the consequence ladder and
facet decay arithmetic without storing a stale flag or changing an artifact lifecycle.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from custom_memory_engine.model.axes import FACETS

Facet = Literal["preference", "goal", "constraint", "context", "decision_pattern", "meta_preference"]
Trust = Literal["provisional", "verified"]
Use = Literal["form", "recommendation", "decision_support"]

# The policy values declared by USER_MODEL.md section 3. They are durations, rather than
# lifecycle settings, because decay changes salience and starts re-verification.
HALF_LIFE_DAYS: dict[Facet, int] = {
    "preference": 180,
    "goal": 90,
    "constraint": 365,
    "context": 14,
    "decision_pattern": 365,
    "meta_preference": 180,
}


class FacetPolicyError(ValueError):
    """A content-free policy validation failure."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def validate_facet(facet: object) -> Facet | None:
    if facet is None:
        return None
    if not isinstance(facet, str) or facet not in FACETS:
        raise FacetPolicyError("facet_invalid")
    return facet  # type: ignore[return-value]


def route_for(*, trust: Trust, use: Use, stale: bool = False, provenance_rendered: bool = True) -> bool:
    """Return whether a facet may influence one consequence under the trust ladder."""
    if trust not in ("provisional", "verified") or use not in ("form", "recommendation", "decision_support"):
        raise FacetPolicyError("trust_or_use_invalid")
    if use == "form":
        return True
    if trust != "verified":
        return False
    if use == "recommendation":
        return not stale
    return not stale and provenance_rendered


def expiry_at(verified_at: datetime, facet: Facet) -> datetime:
    """Return the derived re-verification boundary for a facet."""
    if verified_at.tzinfo is None:
        raise FacetPolicyError("verified_at_must_carry_a_timezone")
    validate_facet(facet)
    return verified_at + timedelta(days=HALF_LIFE_DAYS[facet])


def needs_reverification(verified_at: datetime, facet: Facet, *, as_of: datetime) -> bool:
    if as_of.tzinfo is None:
        raise FacetPolicyError("as_of_must_carry_a_timezone")
    return expiry_at(verified_at, facet) <= as_of


__all__ = [
    "FACETS",
    "HALF_LIFE_DAYS",
    "Facet",
    "FacetPolicyError",
    "Trust",
    "Use",
    "expiry_at",
    "needs_reverification",
    "route_for",
    "validate_facet",
]

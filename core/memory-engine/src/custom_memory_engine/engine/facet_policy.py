"""Pure user-model facet policy primitives.

Facets remain tags on general artifacts. This module owns the consequence ladder and
facet decay arithmetic without storing a stale flag or changing an artifact lifecycle.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from custom_memory_engine.engine.channels import Bound
from custom_memory_engine.engine.expiry import expiry_instant
from custom_memory_engine.model.axes import FACETS, Facet
from custom_memory_engine.profile import DEFAULT_FACET_EXPIRY_DAYS
from custom_memory_engine.scope.provenance import ProvenanceReference, VisibleReference

Trust = Literal["provisional", "verified"]
Use = Literal["form", "recommendation", "decision_support"]

HALF_LIFE_DAYS = DEFAULT_FACET_EXPIRY_DAYS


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
    if stale:
        return False
    if use == "form":
        return True
    if trust != "verified":
        return False
    if use == "recommendation":
        return True
    return provenance_rendered


def facet_uses(
    facet: str | None,
    kind: str,
    lifecycle: str,
    verification: str,
    channel: str,
    bound: Bound | None,
    provenance: tuple[ProvenanceReference, ...],
) -> tuple[Use, ...]:
    """Project uses from the assembled channel, including its derived freshness verdict."""
    if (
        facet in ("preference", "meta_preference")
        and kind == "claim"
        and lifecycle == "asserted"
        and channel == "facts"
    ):
        return ("form",)
    if facet not in FACETS or kind != "abstraction" or lifecycle != "inferred":
        return ()
    if verification == "unverified" and channel == "hypotheses":
        trust: Trust = "provisional"
    elif verification == "verified" and channel == "facts" and bound is not None:
        trust = "verified"
    else:
        return ()
    visible = any(isinstance(ref, VisibleReference) for ref in provenance)
    uses: tuple[Use, ...] = ("form", "recommendation", "decision_support")
    return tuple(use for use in uses if route_for(trust=trust, use=use, provenance_rendered=visible))


def facet_salience(start: datetime, expires_at: datetime, as_of: datetime) -> float:
    """Relative retrieval weight at the database clock using the verified profile window."""
    window = expires_at - start
    if window.total_seconds() <= 0:
        return 0.0
    return 2.0 ** -max(0.0, (as_of - start) / window)


def expiry_at(verified_at: datetime, facet: Facet) -> datetime:
    """Return the derived re-verification boundary for a facet."""
    if verified_at.tzinfo is None:
        raise FacetPolicyError("verified_at_must_carry_a_timezone")
    validate_facet(facet)
    return expiry_instant(verified_at, HALF_LIFE_DAYS[facet])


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
    "facet_salience",
    "facet_uses",
    "needs_reverification",
    "route_for",
    "validate_facet",
]

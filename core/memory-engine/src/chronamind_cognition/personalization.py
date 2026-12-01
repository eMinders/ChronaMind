"""Select evidence for one personalization use from a current scoped public query."""

from dataclasses import dataclass

from chronamind_cognition.facets import PublicEngine
from custom_memory_engine.api.entry import CallerContext, EntryError
from custom_memory_engine.api.facet_predicate import SLOTS, FacetPredicate
from custom_memory_engine.api.read_handlers import Artifact, QueryResult
from custom_memory_engine.engine.channels import render_bounded_text
from custom_memory_engine.engine.facet_policy import Use


async def personalization_context(
    engine: PublicEngine,
    ctx: CallerContext,
    *,
    scope: str,
    use: Use,
    text: str | None = None,
) -> tuple[Artifact, ...]:
    """Return only assembled evidence authorized for the requested consequence, in salience order."""
    if ctx.tier != "B":
        raise EntryError("forbidden")
    if use not in ("form", "recommendation", "decision_support"):
        raise EntryError("validation_error", "use_invalid")
    result = await engine.call(ctx, "query", {"request": {"scope": scope, "mode": "current_state", "text": text}})
    if not isinstance(result, QueryResult) or result.is_audit:
        raise EntryError("precondition_failed", "current_context_required")
    candidates = (item for item in (*result.facts, *result.hypotheses) if use in item.allowed_uses)
    return tuple(sorted(candidates, key=lambda item: item.salience or 0.0, reverse=True))


@dataclass(frozen=True, slots=True)
class Recommendation:
    option: FacetPredicate
    evidence: Artifact


async def recommend_option(
    engine: PublicEngine, ctx: CallerContext, *, scope: str, slot: str
) -> Recommendation | None:
    """Suggest the supported choice for a known slot. Conflicting or unknown choices yield no suggestion."""
    if slot not in SLOTS:
        raise EntryError("validation_error", "unsupported_facet_slot")
    facet, values = SLOTS[slot]
    options = [FacetPredicate.model_validate(dict(facet=facet, slot=slot, value=value)) for value in values]
    evidence = await personalization_context(engine, ctx, scope=scope, use="recommendation")
    matches: dict[str, Recommendation] = {}
    for item in evidence:
        if item.um_facet == facet and item.bound is not None:
            for option in options:
                if item.content == render_bounded_text(option.statement, item.bound):
                    matches.setdefault(option.value, Recommendation(option, item))
    return next(iter(matches.values())) if len(matches) == 1 else None

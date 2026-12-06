"""Propose user-model facets through the public Tier-A API."""

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from custom_memory_engine.api.entry import CallerContext, EntryError
from custom_memory_engine.api.facet_predicate import SLOTS, FacetPredicate, Observation, read_observation


@dataclass(frozen=True)
class FacetProposal:
    predicate: FacetPredicate
    scope: str
    sources: tuple[str, ...]
    support: int
    counter: int
    undetermined: int

    @property
    def ledger(self) -> dict[str, int]:
        return dict(
            support=self.support, counter=self.counter, undetermined=self.undetermined, opportunity=len(self.sources)
        )


def propose_facet(observations: Sequence[Observation], *, scope: str, slot: str) -> FacetProposal | None:
    """Propose on a strict majority and at least two witnesses among the last five opportunities."""
    if slot not in SLOTS:
        raise ValueError("unsupported_facet_slot")
    seen: dict[str, Observation] = {}
    for item in observations:
        if not item.source_id or item.scope != scope:
            raise ValueError("source_identity_or_scope_invalid")
        if seen.setdefault(item.source_id, item) != item:
            raise ValueError("source_observation_conflict")
    history = [item for item in seen.values() if item.slot == slot][-256:]
    start = max(0, len(history) - 5)
    recent = history[start:]
    facet, allowed = SLOTS[slot]
    counts = Counter(item.value for item in recent if item.value in allowed)
    if not counts:
        return None
    value, support = counts.most_common(1)[0]
    if support < 2 or 2 * support <= len(recent):
        return None
    # Retain earlier opportunities while each successive five-turn window supports
    # the same choice. A stable regime can earn a finite-sample bound; a change
    # cannot borrow support from a previous regime.
    while start > 0 and sum(item.value == value for item in history[start - 1 : start + 4]) >= 3:
        start -= 1
    recent = history[start:]
    counts = Counter(item.value for item in recent if item.value in allowed)
    support = counts[value]
    if 2 * support <= len(recent):
        return None
    predicate = FacetPredicate.model_validate(dict(facet=facet, slot=slot, value=value))
    return FacetProposal(
        predicate,
        scope,
        tuple(item.source_id for item in recent),
        support,
        sum(counts.values()) - support,
        len(recent) - sum(counts.values()),
    )


def propose_durable_facet(
    observations: Sequence[Observation | None], *, scope: str, slot: str
) -> FacetProposal | None:
    """Filter the last three chronological opportunities for a persistent categorical choice.

    The three-observation window is the smallest that can distinguish A-B-A from
    A-B-B with a strict grounded majority. In this version the latent choice persists
    with probability .90, and an action matches it with probability .85. Alternatives
    are equiprobable. These are fixed modeling assumptions, independent of the user.
    A posterior below .90 abstains. This score never replaces the engine's bound.
    """
    if slot not in SLOTS:
        raise ValueError("unsupported_facet_slot")
    window = observations[-3:]
    if any(item is not None and item.scope != scope for item in window):
        raise ValueError("source_identity_or_scope_invalid")
    grounded = [item for item in window if item is not None and item.slot == slot]
    if len(grounded) != len(window) or len({item.source_id for item in grounded}) != len(window):
        return None
    candidate = propose_facet(grounded, scope=scope, slot=slot)
    if candidate is None or grounded[-1].value is None:
        return None
    _, values = SLOTS[slot]
    alternatives = len(values) - 1
    posterior = dict.fromkeys(values, 1 / len(values))
    for item in grounded:
        weights = {}
        for value, previous in posterior.items():
            prior = 0.90 * previous + 0.10 * (1 - previous) / alternatives
            likelihood = 1.0 if item.value is None else (0.85 if value == item.value else 0.15 / alternatives)
            weights[value] = prior * likelihood
        total = sum(weights.values())
        posterior = {value: weight / total for value, weight in weights.items()}
    return candidate if posterior[candidate.predicate.value] >= 0.90 else None


class PublicEngine(Protocol):
    async def call(self, ctx: CallerContext, operation: str, arguments: Mapping[str, object]) -> object: ...


async def infer_facet(
    engine: PublicEngine,
    ctx: CallerContext,
    *,
    scope: str,
    slot: str,
    source_ids: Sequence[str],
    method: Mapping[str, str],
    idempotency_key: str | None = None,
) -> object | None:
    """Read ordered source IDs through get and submit an idempotent infer, or abstain."""
    if ctx.tier != "B":
        raise EntryError("forbidden")
    if len(source_ids) > 256:
        raise ValueError("too_many_sources")
    observations = []
    for identifier in dict.fromkeys(source_ids):
        artifact = await engine.call(ctx, "get", {"artifact_id": identifier})
        if getattr(artifact, "scope_path", None) != scope:
            raise EntryError("forbidden")
        if getattr(artifact, "channel", None) != "facts" or (
            getattr(artifact, "kind", None),
            getattr(artifact, "lifecycle", None),
        ) not in (("episode", "observed"), ("claim", "asserted")):
            continue
        content = getattr(artifact, "content", None)
        if not isinstance(content, str):
            continue
        item = read_observation(identifier, scope, content)
        if item is not None:
            observations.append(item)
    candidate = propose_facet(observations, scope=scope, slot=slot)
    if candidate is None:
        return None
    payload = dict(
        scope=scope,
        method=dict(method),
        sources=candidate.sources,
        statement=candidate.predicate.statement,
        predicate=candidate.predicate.model_dump(),
        ledger=candidate.ledger,
    )
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return await engine.call(ctx, "infer", {**payload, "idempotency_key": idempotency_key or f"facet-{digest}"})

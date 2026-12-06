"""Propose provisional relations from a bounded page of grounded public API evidence (C-020).

A run has no write capability. Its counts describe the observed page only. Statistical verification,
independent opportunities and admission belong to C-021. All model calls follow the completed read.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, Protocol, Self, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from custom_memory_engine.api.protected_attributes import contains_protected_attribute
from custom_memory_engine.api.relation_predicate import RelationPredicate as Predicate


class Context(Protocol):
    @property
    def principal(self) -> str: ...
    @property
    def tier(self) -> str: ...
    @property
    def write_scope(self) -> str: ...


class PublicAPI[C: Context](Protocol):
    async def call(self, ctx: C, operation: str, arguments: Mapping[str, object]) -> object: ...


class Embedder(Protocol):
    async def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]: ...


type State = Literal["support", "counter", "undetermined", "outside_context"]
type Arm = Literal["semantic", "entity_cooccurrence", "temporal_window", "scope_conditioned", "procedure_similarity"]


class Score(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    state: State
    # ``outside_context`` asserts that the passage is not about the predicate at all, so there is no
    # span to quote and an empty quote is the correct answer. Every state that speaks about the
    # predicate must still carry a span, and any span that is present must be found in the passage.
    quote: str = Field(default="", max_length=2048)

    @model_validator(mode="after")
    def evidence_state_carries_a_quote(self) -> Self:
        if self.state != "outside_context" and len(self.quote.strip()) < 2:
            raise ValueError("quote_required_for_evidence_state")
        return self


class Provider(Protocol):
    async def propose(self, passages: tuple[str, ...]) -> Predicate | None: ...
    async def score(self, predicate: Predicate, passage: str) -> Score: ...


@dataclass(frozen=True, slots=True)
class Method:
    id: str
    version: str
    params_hash: str


@dataclass(frozen=True, slots=True)
class Evidence:
    artifact_id: str
    source_ids: tuple[str, ...]
    score: Score


@dataclass(frozen=True, slots=True)
class RecallGroup:
    arm: Arm
    artifact_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Candidate:
    """Proposal snapshot for C-021, including the discovery window needed to check disjointness."""

    predicate: Predicate
    scope: str
    method: Method
    window_start: datetime
    window_end: datetime
    proposal_sources: tuple[str, ...]
    evidence: tuple[Evidence, ...]

    @property
    def counts(self) -> tuple[int, int, int]:
        """Return (s, k, u) for this proposal page, excluding observations outside the context."""
        states = [item.score.state for item in self.evidence]
        return states.count("support"), states.count("counter"), states.count("undetermined")


@dataclass(frozen=True, slots=True)
class Generation:
    candidates: tuple[Candidate, ...]
    recall: tuple[RecallGroup, ...]
    abstained: bool = False
    # Which check discarded the attempt, never any source content. An abstention that cannot name
    # its cause cannot be classified, and a confirmatory record has to classify every lost scenario.
    reason: str | None = None


class _Reference(Protocol):
    readable: bool
    scope_path: str
    source_id: str


class _Artifact(Protocol):
    artifact_id: str
    scope_path: str
    kind: str
    lifecycle: str
    content: str
    provenance: Sequence[_Reference]
    steps: Sequence[str] | None


class _Page(Protocol):
    facts: Sequence[_Artifact]
    procedures: Sequence[_Artifact]


def _unit(vector: Sequence[float]) -> tuple[float, ...]:
    length = math.hypot(*vector)
    if not math.isfinite(length) or not length:
        raise ValueError("invalid_embedding")
    return tuple(value / length for value in vector)


def _similar(left: Sequence[float], right: Sequence[float], floor: float) -> bool:
    return math.sumprod(left, right) >= floor


def _groups(
    rows: Sequence[_Artifact],
    vectors: Sequence[Sequence[float]],
    procedures: Sequence[Sequence[float]],
    entity_names: Sequence[str],
    recent_ids: set[str],
    floor: float,
) -> tuple[RecallGroup, ...]:
    groups: list[RecallGroup] = []

    def add(arm: Arm, members: Sequence[int]) -> None:
        if len(members) >= 2:
            group = RecallGroup(arm, tuple(rows[i].artifact_id for i in sorted(members)))
            if group not in groups:
                groups.append(group)

    # Single-link components over normalized embeddings; source order is canonical before clustering.
    remaining = set(range(len(rows)))
    while remaining:
        component = [min(remaining)]
        remaining.remove(component[0])
        for current in component:
            neighbours = sorted(i for i in remaining if _similar(vectors[i], vectors[current], floor))
            remaining.difference_update(neighbours)
            component.extend(neighbours)
        add("semantic", component)
    for name in sorted(set(entity_names)):
        if name.strip():
            mention = re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)", re.IGNORECASE)
            add("entity_cooccurrence", [i for i, row in enumerate(rows) if mention.search(row.content)])
    # Each row satisfied the API window predicate. Exact source scope forms a separate recall arm.
    add("temporal_window", [i for i, row in enumerate(rows) if row.artifact_id in recent_ids])
    for scope in sorted({row.scope_path for row in rows}):
        add("scope_conditioned", [i for i, row in enumerate(rows) if row.scope_path == scope])
    for procedure in procedures:
        add("procedure_similarity", [i for i, v in enumerate(vectors) if _similar(v, procedure, floor)])
    return tuple(groups)


async def generate_candidates[C: Context](
    engine: PublicAPI[C],
    ctx: C,
    *,
    window_start: datetime,
    window_end: datetime,
    method: Method,
    embedder: Embedder,
    provider: Provider,
    entity_names: Sequence[str] = (),
    similarity_floor: float = 0.8,
) -> Generation:
    """Read one Tier-B window, propose from recall groups, then blindly score every eligible fact in scope.

    Entity names are deployment-supplied surface forms. Procedures seed similarity recall but never count
    as observations. Identical group memberships cost one proposal; each arm keeps its own measurement.
    """
    if ctx.tier != "B" or not ctx.write_scope.startswith(f"/u/{ctx.principal}/"):
        raise PermissionError("tier_b_own_scope_required")
    if not 0 < similarity_floor <= 1 or not all(
        (method.id.strip(), method.version.strip(), method.params_hash.strip())
    ):
        raise ValueError("invalid_generation_parameters")
    request = {
        "mode": "historical_window",
        "scope": ctx.write_scope,
        "window_start": window_start,
        "window_end": window_end,
        "limit": 32,
    }
    page = cast(_Page, await engine.call(ctx, "query", {"request": request}))

    # Inference cannot declassify child-scope or opaque provenance into the target scope.
    def grounded(row: _Artifact) -> bool:
        return (
            row.scope_path == ctx.write_scope
            and bool(row.content.strip())
            and bool(row.provenance)
            and all(ref.readable and ref.scope_path == ctx.write_scope for ref in row.provenance)
            and not contains_protected_attribute(row.content, *(row.steps or ()))
        )

    rows = sorted(
        (
            r
            for r in page.facts
            if (r.kind, r.lifecycle) in {("episode", "observed"), ("claim", "asserted")} and grounded(r)
        ),
        key=lambda r: r.artifact_id,
    )
    if len(rows) < 2:
        return Generation((), ())
    # The temporal arm recalls the most recent week of the supplied window using the API's event-range semantics.
    recent_start = max(window_start, window_end - timedelta(days=7))
    recent = (
        page
        if recent_start == window_start
        else cast(_Page, await engine.call(ctx, "query", {"request": {**request, "window_start": recent_start}}))
    )
    recent_ids = {r.artifact_id for r in recent.facts}
    procedures = sorted(
        (r for r in page.procedures if r.kind == "procedure" and grounded(r)), key=lambda r: r.artifact_id
    )
    texts = [r.content for r in rows] + ["\n".join((r.content, *(r.steps or ()))) for r in procedures]
    groups: tuple[RecallGroup, ...] = ()
    try:
        vectors = [_unit(v) for v in await embedder.embed(texts)]
        if len(vectors) != len(texts) or len({len(v) for v in vectors}) != 1:
            raise ValueError("embedding_shape")
        groups = _groups(rows, vectors[: len(rows)], vectors[len(rows) :], entity_names, recent_ids, similarity_floor)
        by_id = {r.artifact_id: r for r in rows}
        proposed: dict[Predicate, set[str]] = {}
        for ids in dict.fromkeys(g.artifact_ids for g in groups):
            predicate = await provider.propose(tuple(by_id[i].content for i in ids))
            if predicate is not None and not contains_protected_attribute(predicate.context, predicate.outcome):
                proposed.setdefault(predicate, set()).update(ids)
        candidates: list[Candidate] = []
        for predicate, sources in proposed.items():
            evidence: list[Evidence] = []
            for row in rows:
                score = await provider.score(predicate, row.content)
                quote = score.quote.strip()
                if quote and score.quote not in row.content:
                    raise ValueError("ungrounded_score")
                if score.state != "outside_context" and not quote:
                    raise ValueError("ungrounded_score")
                evidence.append(Evidence(row.artifact_id, tuple(sorted({r.source_id for r in row.provenance})), score))
            candidate = Candidate(
                predicate, ctx.write_scope, method, window_start, window_end, tuple(sorted(sources)), tuple(evidence)
            )
            if candidate.counts[0]:
                candidates.append(candidate)
        return Generation(tuple(candidates), groups)
    except Exception as error:
        # Provider failures can carry source content. Discard the entire attempt, without logging or saving
        # a prefix, and keep only the error type and message so the caller can classify the loss.
        return Generation((), groups, abstained=True, reason=f"{type(error).__name__}:{error}"[:120])

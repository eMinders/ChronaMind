"""Paired development replay on invented, tenant-local, witnessed user episodes."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from typing import Literal, Protocol

from chronamind_cognition.candidates import (
    Candidate,
    Embedder,
    Method,
    Predicate,
    Provider,
    Score,
    generate_candidates,
)
from custom_memory_engine.api.entry import CallerContext, EntryError
from custom_memory_engine.api.facet_predicate import SLOTS, FacetPredicate, read_observation
from custom_memory_engine.api.read_handlers import Artifact, QueryResult
from custom_memory_engine.api.runtime import Receipt, Rejected
from custom_memory_engine.engine.statistics import ArtifactStats
from custom_memory_engine.scope.provenance import VisibleReference

Arm = Literal["P", "X-freeform"]
Outcome = Literal[
    "proposal", "inferred", "verified", "null", "inconclusive", "rejected", "refuted", "recovered", "duplicate"
]
MAX_SLOTS = 4
METHOD = Method("m-v1-persona", "1", "4e7417b078cfd2f705629996b0b10309445b96422b266fb31030395bcb6c7c8a")


class PublicEngine(Protocol):
    async def call(self, ctx: CallerContext, operation: str, arguments: Mapping[str, object]) -> object: ...


class BlindProvider(Protocol):
    """One prediction from discovery passages. Each invocation makes one attempt without internal retries."""

    async def predict(self, passages: tuple[str, ...]) -> Predicate | None: ...


@dataclass(frozen=True, slots=True)
class Followup:
    start: datetime
    end: datetime
    held_out: tuple[str, ...]
    controls: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SyntheticScenario:
    scenario_id: str
    window_start: datetime
    window_end: datetime
    followup: Followup | None = None
    target_id: str | None = None
    counter_evidence: tuple[Mapping[str, object], ...] = ()

    def __post_init__(self) -> None:
        if not self.scenario_id.strip() or not timedelta(0) < self.window_end - self.window_start <= timedelta(
            weeks=1
        ):
            raise ValueError("invalid_development_window")
        if self.followup and not self.window_end <= self.followup.start < self.followup.end:
            raise ValueError("invalid_followup_window")


@dataclass(frozen=True, slots=True)
class TraceEvent:
    scenario_id: str
    arm: Arm
    outcome: Outcome
    attempts: tuple[str, ...] = ()
    prediction: Predicate | None = None
    artifact_id: str | None = None
    detail: str | None = None
    provenance: tuple[str, ...] = ()
    followup: Followup | None = None

    @property
    def physical_attempts(self) -> int:
        return len(self.attempts)

    @property
    def outputs(self) -> int:
        return int(self.outcome == "proposal")


@dataclass(frozen=True, slots=True)
class G5Trace:
    events: tuple[TraceEvent, ...]
    public_calls: tuple[tuple[str, str], ...]

    @property
    def attempts_by_arm(self) -> dict[Arm, int]:
        return {a: sum(e.physical_attempts for e in self.events if e.arm == a) for a in ("P", "X-freeform")}

    @property
    def outputs_by_arm(self) -> dict[Arm, int]:
        return {a: sum(e.outputs for e in self.events if e.arm == a) for a in ("P", "X-freeform")}


class _PublicCalls:
    def __init__(self, engine: PublicEngine) -> None:
        self.engine = engine
        self.calls: list[tuple[str, str]] = []

    async def call(self, ctx: CallerContext, operation: str, arguments: Mapping[str, object]) -> object:
        self.calls.append((ctx.principal, operation))
        return await self.engine.call(ctx, operation, arguments)


class _DiscoveryPage:
    """Only this already matched, single-week public page is visible during candidate generation."""

    def __init__(self, engine: PublicEngine, freeform_ctx: CallerContext) -> None:
        self.engine = engine
        self.freeform_ctx = freeform_ctx
        self.paired: dict[str, Artifact] = {}
        self.witnesses: set[str] = set()

    async def call(self, ctx: CallerContext, operation: str, arguments: Mapping[str, object]) -> QueryResult:
        request = arguments.get("request")
        if operation != "query" or not isinstance(request, Mapping):
            raise ValueError("unexpected_discovery_operation")
        p = await _exposure(self.engine, ctx, request)
        x = await _exposure(self.engine, self.freeform_ctx, request)
        if tuple(r.content for r in p) != tuple(r.content for r in x):
            raise ValueError("unmatched_discovery_exposure")
        self.witnesses = {ref.source_id for row in p for ref in row.provenance if isinstance(ref, VisibleReference)}
        self.paired = {r.artifact_id: other for r, other in zip(p, x, strict=True)}
        return QueryResult(facts=p)


async def _exposure(engine: PublicEngine, ctx: CallerContext, request: Mapping[str, object]) -> tuple[Artifact, ...]:
    result = await engine.call(ctx, "query", {"request": {**request, "scope": ctx.write_scope}})
    if not isinstance(result, QueryResult) or result.is_audit:
        raise ValueError("invalid_discovery_page")
    rows = (
        r
        for r in result.facts
        if r.kind == "episode"
        and r.lifecycle == "observed"
        and r.scope_path == ctx.write_scope
        and r.provenance
        and all(p.readable and getattr(p, "scope_path", None) == ctx.write_scope for p in r.provenance)
    )
    return tuple(sorted(rows, key=lambda row: (row.content, row.artifact_id)))


class _Model:
    def __init__(self, provider: Provider, embedder: Embedder | None) -> None:
        self.provider = provider
        self.embedder = embedder
        self.prompts: list[tuple[str, ...]] = []
        self.predictions: list[Predicate | None] = []
        self.attempts: list[str] = []

    async def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        if self.embedder is not None:
            self.attempts.append("embed")
            return await self.embedder.embed(texts)
        self.attempts.append("synthetic_embedding")
        return [(1.0, 0.0) for _ in texts]

    async def propose(self, passages: tuple[str, ...]) -> Predicate | None:
        if len(self.prompts) == MAX_SLOTS:
            raise ValueError("proposal_slot_overflow")
        self.prompts.append(passages)
        self.attempts.append("propose")
        prediction = await self.provider.propose(passages)
        self.predictions.append(prediction)
        return prediction

    async def score(self, predicate: Predicate, passage: str) -> Score:
        self.attempts.append("score")
        return await self.provider.score(predicate, passage)


async def _admit(
    engine: PublicEngine,
    ctx: CallerContext,
    s: SyntheticScenario,
    candidate: Candidate,
    proposal: TraceEvent,
    independent: tuple[Artifact, ...] | None,
    family_size: int,
) -> list[TraceEvent]:
    base = replace(proposal, attempts=())
    identity = [s.scenario_id, candidate.scope, candidate.predicate.context, candidate.predicate.outcome]
    predicate = candidate.predicate
    sources = candidate.proposal_sources
    statement = f"For {predicate.context}, I went with {predicate.outcome}."
    choice = read_observation("", ctx.write_scope, statement)
    if choice and choice.value and any(item.score.quote == statement for item in candidate.evidence):
        typed = FacetPredicate.model_validate(dict(facet=SLOTS[choice.slot][0], slot=choice.slot, value=choice.value))
        if independent is not None:
            sources = tuple(
                row.artifact_id
                for row in independent
                if (item := read_observation(row.artifact_id, ctx.write_scope, row.content))
                and item.slot == choice.slot
            )
    else:
        typed = predicate
        if independent is not None:
            sources = tuple(row.artifact_id for row in independent if predicate.observation(row.content) is not None)
    key = "g5-P-" + hashlib.sha256(json.dumps([identity, sorted(sources)]).encode()).hexdigest()
    result = await engine.call(
        ctx,
        "infer",
        {
            "scope": ctx.write_scope,
            "method": asdict(candidate.method),
            "sources": list(sources),
            "predicate": typed.model_dump(),
            "statement": typed.statement,
            "idempotency_key": key,
        },
    )
    if isinstance(result, Rejected):
        return [replace(base, outcome="rejected", detail=result.reason_code)]
    if not isinstance(result, Receipt):
        return [replace(base, outcome="inconclusive", detail="missing_inference_receipt")]
    inferred = replace(base, outcome="inferred", artifact_id=result.id, provenance=sources)
    follow = s.followup
    if not follow or not follow.held_out or not follow.controls:
        return [inferred, replace(inferred, outcome="inconclusive", detail="missing_followup")]
    verdict = replace(inferred, followup=follow)
    try:
        receipt = await engine.call(
            replace(ctx, verification_family_limit=family_size),
            "verify",
            {
                "artifact_id": result.id,
                "verification": {
                    "held_out_split_id": f"{s.scenario_id}-followup",
                    "negative_control_slice_id": f"{s.scenario_id}-controls",
                    "support_context_key": "inference",
                    "held_out_context_key": "followup",
                    "outcome": "verified",
                    "support_window": (s.window_start, follow.start),
                    "held_out_window": (follow.start, follow.end),
                    "support_artifact_ids": sources,
                    "held_out_artifact_ids": follow.held_out,
                    "negative_control_artifact_ids": follow.controls,
                },
            },
        )
        stats = await engine.call(ctx, "stats", {"artifact_id": result.id})
        artifact = await engine.call(ctx, "get", {"artifact_id": result.id})
        if (
            isinstance(artifact, Artifact)
            and artifact.channel == "facts"
            and isinstance(receipt, Receipt)
            and receipt.id == result.id
            and receipt.effect == "verified"
            and isinstance(stats, ArtifactStats)
            and stats.verification == "verified"
            and stats.windows_disjoint is True
            and stats.confidence is not None
            and all(
                set(actual) == set(expected)
                for actual, expected in (
                    (stats.verified_support_ids, sources),
                    (stats.verified_held_out_ids, follow.held_out),
                    (stats.verified_negative_control_ids, follow.controls),
                )
            )
        ):
            return [inferred, replace(verdict, outcome="verified")]
        return [inferred, replace(verdict, outcome="inconclusive", detail="verification_evidence_missing")]
    except EntryError as exc:
        return [
            inferred,
            replace(
                verdict,
                outcome="rejected" if exc.code == "precondition_failed" else "inconclusive",
                detail=exc.detail or exc.code,
            ),
        ]


async def run_g5_trace(
    engine: PublicEngine,
    ctx: CallerContext,
    scenarios: Sequence[SyntheticScenario],
    *,
    freeform_ctx: CallerContext,
    provider: Provider,
    blind_provider: BlindProvider,
    development_only: bool = True,
    embedder: Embedder | None = None,
) -> G5Trace:
    """Run one synthetic discovery page per arm with single-attempt, retry-free model adapters.

    Attempts count model invocations, including failed invocations and the embedding batch.
    By default the deterministic embedding places every observation in one semantic group.
    Outputs count emitted predictions. After both predictions, a bounded public query supplies
    inference witnesses through the start of follow-up, excluding every discovery artifact and source.
    Public reads and writes are logged separately in call order.
    """
    if not development_only:
        raise ValueError("g5_public_runtime_development_only")
    if ctx.principal == freeform_ctx.principal or any(
        c.tier != "B" or c.write_scope != f"/u/{c.principal}/" for c in (ctx, freeform_ctx)
    ):
        raise ValueError("separate_tier_b_tenants_required")
    if len({s.scenario_id for s in scenarios}) != len(scenarios):
        raise ValueError("duplicate_scenario")
    audited = _PublicCalls(engine)
    events: list[TraceEvent] = []
    for s in scenarios:
        page = _DiscoveryPage(audited, freeform_ctx)
        model = _Model(provider, embedder)
        generated = await generate_candidates(
            page,
            ctx,
            window_start=s.window_start,
            window_end=s.window_end,
            method=METHOD,
            embedder=model,
            provider=model,
        )
        groups = tuple(dict.fromkeys(group.artifact_ids for group in generated.recall))
        if max(len(groups), len(generated.candidates)) > MAX_SLOTS:
            raise ValueError("proposal_slot_overflow")
        attempts = tuple(model.attempts)
        seen: set[Predicate] = set()
        # A failed provider can stop the generator partway through its recall groups.
        for index, passages in enumerate(model.prompts):
            ids = groups[index]
            rows = tuple(page.paired[i] for i in ids)
            if passages != tuple(r.content for r in rows):
                raise ValueError("unmatched_discovery_exposure")
            xe = TraceEvent(
                s.scenario_id, "X-freeform", "null", ("predict",), provenance=tuple(r.artifact_id for r in rows)
            )
            try:
                prediction = await blind_provider.predict(passages)
                if prediction is not None:
                    xe = replace(xe, outcome="duplicate" if prediction in seen else "proposal", prediction=prediction)
                    seen.add(prediction)
            except Exception as exc:
                xe = replace(xe, outcome="inconclusive", detail=type(exc).__name__)
            events.append(xe)
        proposed: set[Predicate] = set()
        for ids, prediction in zip(groups, model.predictions, strict=False):
            if prediction is not None:
                if prediction in proposed:
                    events.append(TraceEvent(s.scenario_id, "P", "duplicate", prediction=prediction, provenance=ids))
                proposed.add(prediction)
        if "propose" not in attempts:
            events.append(TraceEvent(s.scenario_id, "X-freeform", "null"))
        if not generated.candidates:
            events.append(
                TraceEvent(
                    s.scenario_id,
                    "P",
                    "inconclusive" if generated.abstained else "null",
                    attempts,
                    provenance=tuple(page.paired),
                )
            )
        independent = None
        if generated.candidates and s.followup:
            rows = await _exposure(
                audited,
                ctx,
                {
                    "mode": "historical_window",
                    "window_start": s.window_start,
                    "window_end": s.followup.start,
                    "limit": 256,
                },
            )
            observed = set(page.paired).union(r.artifact_id for r in rows)
            if observed.intersection(s.followup.held_out + s.followup.controls):
                raise ValueError("overlapping_inference_and_followup")
            independent = tuple(
                row
                for row in rows
                if row.artifact_id not in page.paired
                and page.witnesses.isdisjoint(
                    ref.source_id for ref in row.provenance if isinstance(ref, VisibleReference)
                )
            )
        family_size = max(len(proposed), ctx.verification_family_limit or 0)
        for candidate in generated.candidates:
            pe = TraceEvent(
                s.scenario_id, "P", "proposal", attempts, candidate.predicate, provenance=candidate.proposal_sources
            )
            attempts = ()
            events.append(pe)
            try:
                events.extend(await _admit(audited, ctx, s, candidate, pe, independent, family_size))
            except EntryError as exc:
                events.append(replace(pe, outcome="inconclusive", attempts=(), detail=exc.detail or exc.code))
        if s.target_id and s.counter_evidence:
            ref = await audited.call(
                ctx,
                "refute",
                {
                    "artifact_id": s.target_id,
                    "reason": "synthetic_counter_observed",
                    "counter_evidence": list(s.counter_evidence),
                },
            )
            if isinstance(ref, Receipt):
                events.append(
                    TraceEvent(
                        s.scenario_id,
                        "P",
                        "recovered" if ref.effect == "recovered" else "refuted",
                        artifact_id=ref.id,
                        detail=ref.effect,
                    )
                )
    return G5Trace(tuple(events), tuple(audited.calls))

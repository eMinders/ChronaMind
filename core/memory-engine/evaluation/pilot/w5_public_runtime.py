"""Paired development replay on invented, tenant-local, witnessed user episodes."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from typing import Literal, Protocol

from chronamind_cognition.candidates import Candidate, Method, Predicate, Provider, Score, generate_candidates
from chronamind_cognition.facets import infer_facet
from custom_memory_engine.api.entry import CallerContext, EntryError
from custom_memory_engine.api.read_handlers import Artifact, QueryResult
from custom_memory_engine.api.runtime import Receipt, Rejected
from custom_memory_engine.engine.statistics import ArtifactStats

Arm = Literal["P", "X-freeform"]
Outcome = Literal["proposal", "inferred", "verified", "null", "inconclusive", "rejected", "refuted", "recovered"]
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

    def __init__(self, rows: tuple[Artifact, ...]) -> None:
        self.page = QueryResult(facts=rows)

    async def call(self, ctx: CallerContext, operation: str, arguments: Mapping[str, object]) -> QueryResult:
        if operation != "query":
            raise ValueError("unexpected_discovery_operation")
        return self.page


async def _exposure(engine: PublicEngine, ctx: CallerContext, s: SyntheticScenario) -> tuple[Artifact, ...]:
    result = await engine.call(
        ctx,
        "query",
        {
            "request": {
                "mode": "historical_window",
                "scope": ctx.write_scope,
                "window_start": s.window_start,
                "window_end": s.window_end,
                "limit": 64,
            }
        },
    )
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
    def __init__(self, provider: Provider) -> None:
        self.provider = provider
        self.attempts: list[str] = []

    async def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        self.attempts.append("synthetic_embedding")
        return [(1.0, 0.0) for _ in texts]

    async def propose(self, passages: tuple[str, ...]) -> Predicate | None:
        self.attempts.append("propose")
        return await self.provider.propose(tuple(sorted(passages)))

    async def score(self, predicate: Predicate, passage: str) -> Score:
        self.attempts.append("score")
        return await self.provider.score(predicate, passage)


async def _admit(
    engine: PublicEngine, ctx: CallerContext, s: SyntheticScenario, candidate: Candidate, proposal: TraceEvent
) -> list[TraceEvent]:
    base = replace(proposal, attempts=())
    support, counter, unknown = candidate.counts
    facet_statement = f"For {candidate.predicate.context}, I went with {candidate.predicate.outcome}."
    if candidate.evidence and all(
        item.score.state == "support" and item.score.quote == facet_statement for item in candidate.evidence
    ):
        result = await infer_facet(
            engine,
            ctx,
            scope=ctx.write_scope,
            slot=candidate.predicate.context,
            source_ids=candidate.proposal_sources,
            method=asdict(candidate.method),
        )
    else:
        result = await engine.call(
            ctx,
            "infer",
            {
                "scope": ctx.write_scope,
                "method": asdict(candidate.method),
                "sources": list(candidate.proposal_sources),
                "predicate": candidate.predicate.model_dump(),
                "statement": candidate.predicate.statement,
                "ledger": dict(
                    support=support, counter=counter, undetermined=unknown, opportunity=support + counter + unknown
                ),
                "idempotency_key": f"g5-{s.scenario_id}-P",
            },
        )
    if isinstance(result, Rejected):
        return [replace(base, outcome="rejected", detail=result.reason_code)]
    if not isinstance(result, Receipt):
        return [replace(base, outcome="inconclusive", detail="missing_inference_receipt")]
    inferred = replace(base, outcome="inferred", artifact_id=result.id)
    follow = s.followup
    if not follow or not follow.held_out or not follow.controls:
        return [inferred, replace(inferred, outcome="inconclusive", detail="missing_followup")]
    verdict = replace(inferred, followup=follow)
    try:
        receipt = await engine.call(
            replace(ctx, verification_family_limit=1),
            "verify",
            {
                "artifact_id": result.id,
                "verification": {
                    "held_out_split_id": f"{s.scenario_id}-followup",
                    "negative_control_slice_id": f"{s.scenario_id}-controls",
                    "support_context_key": "discovery",
                    "held_out_context_key": "followup",
                    "outcome": "verified",
                    "support_window": (s.window_start, s.window_end),
                    "held_out_window": (follow.start, follow.end),
                    "support_artifact_ids": candidate.proposal_sources,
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
                    (stats.verified_support_ids, candidate.proposal_sources),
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
) -> G5Trace:
    """Run one synthetic discovery page per arm with single-attempt, retry-free model adapters.

    Attempts count model invocations, including failed invocations and the deterministic embedding batch.
    Outputs count emitted predictions. Public reads and writes are logged separately in call order.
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
        p, x = await _exposure(audited, ctx, s), await _exposure(audited, freeform_ctx, s)
        passages = tuple(r.content for r in x)
        if passages != tuple(r.content for r in p):
            raise ValueError("unmatched_discovery_exposure")
        model = _Model(provider)
        generated = await generate_candidates(
            _DiscoveryPage(p),
            ctx,
            window_start=s.window_start,
            window_end=s.window_end,
            method=METHOD,
            embedder=model,
            provider=model,
        )
        pe = TraceEvent(
            s.scenario_id,
            "P",
            "inconclusive" if generated.abstained else "null",
            tuple(model.attempts),
            provenance=tuple(r.artifact_id for r in p),
        )
        xe = TraceEvent(s.scenario_id, "X-freeform", "null", provenance=tuple(r.artifact_id for r in x))
        if passages:
            xe = replace(xe, attempts=("predict",))
            try:
                prediction = await blind_provider.predict(passages)
                if prediction is not None:
                    xe = replace(xe, outcome="proposal", prediction=prediction)
            except Exception as exc:
                xe = replace(xe, outcome="inconclusive", detail=type(exc).__name__)
        if generated.candidates:
            (candidate,) = generated.candidates
            pe = replace(pe, outcome="proposal", prediction=candidate.predicate, provenance=candidate.proposal_sources)
            events.extend([pe, xe])
            try:
                events.extend(await _admit(audited, ctx, s, candidate, pe))
            except EntryError as exc:
                events.append(replace(pe, outcome="inconclusive", attempts=(), detail=exc.detail or exc.code))
        else:
            events.extend([pe, xe])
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

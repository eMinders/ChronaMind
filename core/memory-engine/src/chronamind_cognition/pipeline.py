"""Run a bounded development reflection against the deployed public engine."""

import asyncio
import json
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass
from hashlib import sha256
from time import monotonic_ns
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter

from chronamind_cognition.accounting import Configuration, ReflectionMeter, flush_pending
from chronamind_cognition.candidates import Embedder, Method, Provider, generate_candidates
from chronamind_cognition.contradiction_watcher import WatchJournal, watch_contradictions
from chronamind_cognition.facets import infer_facet
from chronamind_cognition.scheduler import (
    CompletedBlock,
    PublicEngine,
    ReflectionLook,
    ReflectionQueue,
    Trigger,
    enqueue_reflection,
    run_reflection,
)
from custom_memory_engine.api.entry import CallerContext
from custom_memory_engine.api.relation_predicate import RelationPredicate
from custom_memory_engine.api.runtime import Receipt

Identifier = Annotated[str, Field(min_length=1, max_length=256)]


class _Work(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    anchor: Identifier
    method_family: Identifier
    predicate_key: Identifier = "statement"
    blocks: Annotated[tuple[CompletedBlock, ...], Field(min_length=1, max_length=4096)]


class Discover(_Work):
    trigger: Trigger = "explicit"
    operation: Literal["inference"]
    method: Method
    window_start: AwareDatetime
    window_end: AwareDatetime
    entity_names: Annotated[tuple[Identifier, ...], Field(max_length=32)] = ()
    predicate: RelationPredicate | None = None


class UpdateFacet(_Work):
    trigger: Trigger = "explicit"
    operation: Literal["facet"]
    method: Method
    slot: Identifier
    source_ids: Annotated[tuple[Identifier, ...], Field(min_length=2, max_length=256)]


class CheckContradiction(_Work):
    operation: Literal["watcher"]
    trigger: Literal["contradiction"] = "contradiction"
    association_id: Identifier


class DevelopmentSplit(BaseModel):
    """Only independent development pins are accepted. Admission belongs to the public verifier."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    held_out_split_id: Identifier
    negative_control_slice_id: Identifier
    support_window: tuple[AwareDatetime, AwareDatetime]
    held_out_window: tuple[AwareDatetime, AwareDatetime]
    support_context_key: Identifier
    held_out_context_key: Identifier
    support_artifact_ids: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=256)]
    held_out_artifact_ids: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=4096)]
    negative_control_artifact_ids: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=256)]


class Verify(_Work):
    trigger: Trigger = "explicit"
    operation: Literal["verification"]
    split: DevelopmentSplit


Work = Annotated[Discover | UpdateFacet | CheckContradiction | Verify, Field(discriminator="operation")]
WORK = TypeAdapter(Work)
_DEFAULT_CONFIG = Configuration()


@dataclass(frozen=True, slots=True)
class RunResult:
    state: str
    effect: str | None = None
    artifact_id: str | None = None


async def run_development_reflection(
    engine: PublicEngine,
    ctx: CallerContext,
    work: Work,
    *,
    queue: ReflectionQueue,
    clock: Callable[[], int],
    embedder: Embedder | None = None,
    provider: Provider | None = None,
    configuration: Configuration = _DEFAULT_CONFIG,
) -> RunResult:
    """Enqueue and service this exact work specification, including after a process restart.

    Supply completed development blocks in their original order. Only their hashes,
    failure count and the request digest reach the queue. Repeat the request after a retry.
    """
    identity = json.dumps([work.model_dump(mode="json"), asdict(configuration)], sort_keys=True, separators=(",", ":"))
    digest = sha256(identity.encode()).hexdigest()

    async def deliver() -> bool:
        try:
            async with asyncio.timeout(5):
                await flush_pending(queue, engine, ctx, digest, configuration)
            return True
        except Exception:
            return False

    if not await deliver():
        return RunResult("accounting_pending")
    enqueued = await enqueue_reflection(
        queue,
        engine,
        ctx,
        artifact_id=work.anchor,
        method_family=work.method_family,
        predicate_key=work.predicate_key,
        trigger=work.trigger,
        blocks=work.blocks,
        now=clock(),
        work_digest=digest,
        lane=work.operation,
        association_id=work.association_id if isinstance(work, CheckContradiction) else None,
    )
    if enqueued not in {"queued", "duplicate"}:
        return RunResult(enqueued)
    effect = artifact_id = None

    async def execute(
        public: PublicEngine, caller: CallerContext, look: ReflectionLook, meter: ReflectionMeter
    ) -> Literal["completed", "suppressed"]:
        nonlocal effect, artifact_id
        if isinstance(work, Discover):
            if provider is None or embedder is None or work.window_end <= work.window_start:
                return "suppressed"
            page = await generate_candidates(
                public,
                caller,
                window_start=work.window_start,
                window_end=work.window_end,
                method=work.method,
                embedder=meter,
                provider=meter,
                entity_names=work.entity_names,
            )
            candidates = [
                item for item in page.candidates if work.predicate is None or item.predicate == work.predicate
            ]
            if page.abstained or not candidates:
                return "suppressed"
            # A lease reserves one idempotent write. Break ties independently of the provider's output order.
            candidate = min(candidates, key=lambda item: item.predicate.statement)
            sources = [item.artifact_id for item in candidate.evidence]
            if work.anchor not in sources:
                return "suppressed"
            s, k, u = candidate.counts
            result = await public.call(
                caller,
                "infer",
                dict(
                    scope=caller.write_scope,
                    method=asdict(candidate.method),
                    statement=candidate.predicate.statement,
                    predicate=candidate.predicate.model_dump(),
                    sources=sources,
                    ledger=dict(support=s, counter=k, undetermined=u, opportunity=s + k + u),
                    idempotency_key=look.idempotency_key,
                ),
            )
        elif isinstance(work, UpdateFacet):
            if work.anchor not in work.source_ids:
                return "suppressed"
            result = await infer_facet(
                public,
                caller,
                scope=caller.write_scope,
                slot=work.slot,
                source_ids=work.source_ids,
                method=asdict(work.method),
                idempotency_key=look.idempotency_key,
            )
        elif isinstance(work, CheckContradiction):
            notices = await watch_contradictions(
                public, caller, [work.association_id], journal=WatchJournal(queue.path), budget=1
            )
            if not notices:
                return "suppressed"
            effect, artifact_id = notices[0].action, notices[0].artifact_id
            return "completed" if effect != "refuse" else "suppressed"
        else:
            record = work.split.model_dump(mode="json")
            result = await public.call(
                caller, "verify", {"artifact_id": work.anchor, "verification": {**record, "outcome": "verified"}}
            )
        if not isinstance(result, Receipt):
            return "suppressed"
        effect, artifact_id = result.effect, result.id
        return "completed"

    final_cost: tuple[str, int, str] | None = None

    async def dispatch(
        public: PublicEngine, caller: CallerContext, look: ReflectionLook
    ) -> Literal["completed", "suppressed"]:
        nonlocal final_cost
        meter = ReflectionMeter(
            look,
            provider,
            embedder,
            queue.limits.calls_per_attempt,
            lambda batch, seq, data: queue.stage_cost(caller, look, batch, seq, data),
        )
        started = monotonic_ns()
        completed = False
        try:
            outcome = await execute(public, caller, look, meter)
            completed = outcome == "completed"
            return outcome
        finally:
            ref = artifact_id if completed and effect not in ("confirm", "reverify") else None
            meter.finish(work.operation, succeeded=completed, elapsed_ns=monotonic_ns() - started, ref=ref)
            final_cost = meter.final_cost

    state = await run_reflection(
        queue, engine, ctx, clock=clock, work_digest=digest, dispatch=dispatch, final_cost=lambda: final_cost
    )
    if not await deliver():
        return RunResult("accounting_pending", effect, artifact_id)
    if state == "idle" and enqueued == "duplicate":
        try:
            state = await asyncio.to_thread(queue.pending, ctx, digest) or "duplicate"
        except sqlite3.Error:
            state = "queue_failure"
    return RunResult(state, effect, artifact_id)

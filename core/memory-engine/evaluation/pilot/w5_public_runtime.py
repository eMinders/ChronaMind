"""Development-only G5 producer over the public cognition and engine APIs.

This module is deliberately a small operator harness.  It accepts only invented scenarios, keeps each arm's
state and attempt meter separate, and never reaches protected handlers or a benchmark split.  The proposed arm uses
the public cognition proposer and then submits its candidate through ``Engine.call('infer')``.  The X-freeform arm
uses only public ``query``/``get`` calls and records the free-form context it would expose.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol, cast

from chronamind_cognition.candidates import Embedder, Method, Predicate, Provider, Score, generate_candidates
from custom_memory_engine.api.entry import CallerContext, EntryError
from custom_memory_engine.api.read_handlers import QueryResult
from custom_memory_engine.api.runtime import Receipt

Arm = Literal["P", "X-freeform"]
Outcome = Literal["proposal", "admitted", "null", "refuted", "recovered", "abstained", "error"]


class PublicEngine(Protocol):
    async def call(self, ctx: CallerContext, operation: str, arguments: Mapping[str, object]) -> object: ...


@dataclass(frozen=True, slots=True)
class SyntheticScenario:
    """A caller-supplied invented scenario. IDs refer only to rows in the disposable test world."""

    scenario_id: str
    window_start: datetime
    window_end: datetime
    predicate: Predicate
    source_ids: tuple[str, ...] = ()
    target_id: str | None = None
    counter_evidence: tuple[Mapping[str, object], ...] = ()
    refute_reason: str = "synthetic_counter_observed"
    method: Method = field(
        default_factory=lambda: Method(
            "m-v1-persona",
            "1",
            "4e7417b078cfd2f705629996b0b10309445b96422b266fb31030395bcb6c7c8a",
        )
    )

    def __post_init__(self) -> None:
        if not self.scenario_id.strip() or not self.source_ids and self.target_id is None:
            raise ValueError("synthetic_scenario_requires_identity")
        if self.window_end <= self.window_start:
            raise ValueError("synthetic_window_invalid")


@dataclass(frozen=True, slots=True)
class AttemptMeter:
    physical_attempts: int = 0
    outputs: int = 0


@dataclass(frozen=True, slots=True)
class TraceEvent:
    scenario_id: str
    arm: Arm
    outcome: Outcome
    physical_attempts: int
    outputs: int
    artifact_id: str | None = None
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class G5Trace:
    events: tuple[TraceEvent, ...]

    @property
    def attempts_by_arm(self) -> dict[Arm, int]:
        return {
            arm: sum(event.physical_attempts for event in self.events if event.arm == arm)
            for arm in ("P", "X-freeform")
        }

    @property
    def outputs_by_arm(self) -> dict[Arm, int]:
        return {arm: sum(event.outputs for event in self.events if event.arm == arm) for arm in ("P", "X-freeform")}


class _SyntheticEmbedder(Embedder):
    dimensions = 2
    model = "synthetic-g5"

    def __init__(self, meter: list[int]) -> None:
        self._meter = meter

    async def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        self._meter[0] += 1
        return [(1.0, 0.0) for _ in texts]


class _SyntheticProvider(Provider):
    def __init__(self, predicate: Predicate, meter: list[int]) -> None:
        self.predicate = predicate
        self._meter = meter

    async def propose(self, passages: tuple[str, ...]) -> Predicate | None:
        self._meter[0] += 1
        return self.predicate if passages else None

    async def score(self, predicate: Predicate, passage: str) -> Score:
        self._meter[0] += 1
        state = predicate.observation(passage) or "undetermined"
        allowed = Literal["support", "counter", "undetermined", "outside_context"]
        return Score(state=cast(allowed, state), quote=passage)


def _error_detail(error: EntryError) -> str:
    return error.detail or error.code


async def _proposed(
    engine: PublicEngine, ctx: CallerContext, scenario: SyntheticScenario
) -> tuple[list[TraceEvent], int]:
    meter = [0]
    generated = await generate_candidates(
        engine,
        ctx,
        window_start=scenario.window_start,
        window_end=scenario.window_end,
        method=scenario.method,
        embedder=_SyntheticEmbedder(meter),
        provider=_SyntheticProvider(scenario.predicate, meter),
    )
    if generated.abstained or not generated.candidates:
        return [TraceEvent(scenario.scenario_id, "P", "null", meter[0], 0)], meter[0]
    candidate = generated.candidates[0]
    event = TraceEvent(scenario.scenario_id, "P", "proposal", meter[0], 1)
    arguments = {
        "scope": ctx.write_scope,
        "method": {
            "id": candidate.method.id,
            "version": candidate.method.version,
            "params_hash": candidate.method.params_hash,
        },
        "sources": list(candidate.proposal_sources),
        "statement": candidate.predicate.statement,
        "predicate": candidate.predicate.model_dump(),
        "ledger": dict(
            support=candidate.counts[0],
            counter=candidate.counts[1],
            undetermined=candidate.counts[2],
            opportunity=len(candidate.evidence),
        ),
        "idempotency_key": f"g5-{scenario.scenario_id}-P",
    }
    try:
        result = await engine.call(ctx, "infer", arguments)
    except EntryError as error:
        return [event, TraceEvent(scenario.scenario_id, "P", "error", 0, 0, detail=_error_detail(error))], meter[0]
    if isinstance(result, Receipt):
        return [event, TraceEvent(scenario.scenario_id, "P", "admitted", 0, 1, result.id, result.effect)], meter[0]
    return [event, TraceEvent(scenario.scenario_id, "P", "abstained", 0, 0)], meter[0]


async def _freeform(engine: PublicEngine, ctx: CallerContext, scenario: SyntheticScenario) -> tuple[TraceEvent, int]:
    result = await engine.call(
        ctx,
        "query",
        {
            "request": {
                "mode": "historical_window",
                "scope": ctx.write_scope,
                "window_start": scenario.window_start,
                "window_end": scenario.window_end,
                "limit": 32,
            }
        },
    )
    if not isinstance(result, QueryResult) or not result.facts:
        return TraceEvent(scenario.scenario_id, "X-freeform", "null", 0, 0), 0
    outputs = 0
    for artifact in result.facts:
        await engine.call(ctx, "get", {"artifact_id": artifact.artifact_id})
        outputs += 1
    return TraceEvent(scenario.scenario_id, "X-freeform", "proposal", 0, outputs, detail="freeform_context"), 0


async def run_g5_trace(
    engine: PublicEngine,
    ctx: CallerContext,
    scenarios: Sequence[SyntheticScenario],
    *,
    development_only: bool = True,
) -> G5Trace:
    """Produce a bounded G5 development trace through public calls only.

    Refutation and recovery are attempted after the two arm observations when the scenario supplies a target and
    grounded counter evidence.  A missing target is recorded as a null arm event.  All exceptions from public calls
    become static trace events so one synthetic arm cannot contaminate another.
    """
    if not development_only:
        raise ValueError("g5_public_runtime_development_only")
    events: list[TraceEvent] = []
    for scenario in scenarios:
        proposed, _ = await _proposed(engine, ctx, scenario)
        events.extend(proposed)
        try:
            events.append(await _freeform(engine, ctx, scenario))
        except EntryError as error:
            events.append(TraceEvent(scenario.scenario_id, "X-freeform", "error", 0, 0, detail=_error_detail(error)))
        if scenario.target_id is None or not scenario.counter_evidence:
            continue
        try:
            result = await engine.call(
                ctx,
                "refute",
                {
                    "artifact_id": scenario.target_id,
                    "reason": scenario.refute_reason,
                    "counter_evidence": list(scenario.counter_evidence),
                },
            )
        except EntryError as error:
            events.append(TraceEvent(scenario.scenario_id, "P", "error", 0, 0, detail=_error_detail(error)))
            continue
        if isinstance(result, Receipt):
            outcome: Outcome = "recovered" if result.effect == "recovered" else "refuted"
            events.append(TraceEvent(scenario.scenario_id, "P", outcome, 0, 1, result.id, result.effect))
    return G5Trace(tuple(events))


__all__ = ["G5Trace", "SyntheticScenario", "TraceEvent", "run_g5_trace"]

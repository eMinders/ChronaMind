"""Public G5b runtime rehearsal on invented turns. No edition loader or protected scorer access."""

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Literal

from chronamind_cognition.facets import PublicEngine, infer_facet
from chronamind_cognition.personalization import personalization_context, recommend_option
from chronamind_cognition.scheduler import (
    CompletedBlock,
    ReflectionLimits,
    ReflectionLook,
    ReflectionQueue,
    enqueue_reflection,
    run_reflection,
)
from custom_memory_engine.api.entry import CallerContext
from custom_memory_engine.api.facet_predicate import read_observation
from custom_memory_engine.api.lifecycle_handlers import ConstraintList
from custom_memory_engine.api.runtime import Receipt
from custom_memory_engine.engine.statistics import ArtifactStats
from custom_memory_engine.grounding.sources import canonical_hash
from custom_memory_engine.scope.provenance import VisibleReference
from evaluation.pilot.w5_gate_analysis import MODEL_FORM_BUDGETS

CYCLES = 7


ARMS = ("P-0", "P-5", "P-10", "X-static", "X-asserted-only", "X-nomodel", "X-nosticky")
LEVELS = ("consistent", "violation", "change")
CATEGORIES = {"blue": "cool", "amber": "warm"}
START = datetime(2019, 1, 7, tzinfo=UTC)


@dataclass(frozen=True)
class Turn:
    key: str
    time: datetime
    text: str


def archive() -> tuple[Turn, ...]:
    """Two historical options with independent discovery, verification and outside-context weeks."""
    turns = []
    for slot, value in enumerate(CATEGORIES):
        for index in range(128):
            week = slot * 90 + max(0, index - 39)
            # A separate cluster of outside-context observations exercises the negative control.
            context, action = (slot, value) if index < 120 else (1 - slot, ("amber", "blue")[slot])
            text = f"For context_{context}, I went with action_{context}_{action}."
            turns.append(Turn(f"archive-{slot}-{index}", START + timedelta(weeks=week), text))
    return tuple(sorted(turns, key=lambda event: event.time))


async def ingest(engine: PublicEngine, user: CallerContext, turn: Turn) -> str:
    source = {
        "type": "turn",
        "ref": f"{user.principal}-{turn.key}",
        "span": turn.text,
        "content_hash": canonical_hash(turn.text),
    }
    result = await engine.call(
        user,
        "ingest_episode",
        {
            "scope": user.write_scope,
            "source": source,
            "content": turn.text,
            "event_time": turn.time.isoformat(),
            "idempotency_key": turn.key,
        },
    )
    if not isinstance(result, Receipt):
        raise ValueError("observation_not_ingested")
    return result.id


async def verify_archive(
    engine: PublicEngine, agent: CallerContext, method: Mapping[str, str], ids: Mapping[str, str]
) -> None:
    for slot in range(2):
        start = START + timedelta(weeks=slot * 90)
        sources = [ids[f"archive-{slot}-{i}"] for i in range(128)]
        target = await infer_facet(
            engine, agent, scope=agent.write_scope, slot=f"context_{slot}", source_ids=sources[:40], method=method
        )
        if not isinstance(target, Receipt):
            raise ValueError("historical_facet_missing")
        await engine.call(
            agent,
            "verify",
            {
                "artifact_id": target.id,
                "verification": {
                    "held_out_split_id": f"held-{slot}",
                    "negative_control_slice_id": f"outside-{slot}",
                    "support_window": [start.isoformat(), (start + timedelta(weeks=1)).isoformat()],
                    "held_out_window": [(start + timedelta(weeks=w)).isoformat() for w in (1, 89)],
                    "support_context_key": "discovery",
                    "held_out_context_key": "later",
                    "support_artifact_ids": sources[:40],
                    "held_out_artifact_ids": sources[40:120],
                    "negative_control_artifact_ids": sources[120:],
                    "outcome": "verified",
                },
            },
        )


@dataclass(frozen=True)
class Episode:
    step: int
    form: str
    personalized: bool
    offered: str | None
    surfaced: tuple[str, ...]


@dataclass(frozen=True)
class Cycle:
    number: int
    outcome: str
    rederived_id: str | None


@dataclass(frozen=True)
class Correction:
    artifact_id: str
    predicate: str
    scope: str
    active_constraint: bool
    cycles: tuple[Cycle, ...]


async def probe(
    engine: PublicEngine,
    user: CallerContext,
    agent: CallerContext,
    method: Mapping[str, str],
    sources: Sequence[str],
    path: Path,
) -> Correction:
    """Revisit the same pre-dissent sources through seven explicit scheduler looks, with no lift."""

    async def infer(public: PublicEngine, ctx: CallerContext, key: str) -> Receipt:
        result = await infer_facet(
            public,
            ctx,
            scope=ctx.write_scope,
            slot="context_2",
            source_ids=sources,
            method=method,
            idempotency_key=key,
        )
        if not isinstance(result, Receipt):
            raise ValueError("dissent_probe_inference_missing")
        return result

    initial = await infer(engine, agent, "probe-initial")
    args = {"artifact_id": initial.id}
    await engine.call(user, "dissent", args)
    stats = await engine.call(agent, "stats", args)
    if (
        not isinstance(stats, ArtifactStats)
        or stats.lifecycle != "retired"
        or not stats.predicate_key
        or not stats.method_family
    ):
        raise ValueError("dissent_target_missing")
    listing = await engine.call(user, "constraints", {"include_lifted": False})
    if not isinstance(listing, ConstraintList):
        raise ValueError("missing_constraints")
    binding = any(
        (c.scope_path, c.method_family, c.predicate_key)
        == (agent.write_scope, stats.method_family, stats.predicate_key)
        for c in listing.constraints
    )
    queue = ReflectionQueue(path, ReflectionLimits(CYCLES, 1, 10, 2, CYCLES, 1))
    blocks = []
    cycles = []
    for cycle in range(1, CYCLES + 1):
        blocks.append(CompletedBlock(hashlib.sha256(f"scheduled-{cycle}".encode()).hexdigest(), False))
        queued = await enqueue_reflection(
            queue,
            engine,
            agent,
            artifact_id=sources[-1],
            method_family=stats.method_family,
            predicate_key=stats.predicate_key,
            trigger="explicit",
            blocks=blocks,
            now=cycle,
            lane="facet",
        )
        if queued != "queued":
            raise ValueError(f"reflection_not_queued:{queued}")
        receipts: list[str] = []

        async def dispatch(
            public: PublicEngine, ctx: CallerContext, look: ReflectionLook, receipts: list[str] = receipts
        ) -> Literal["completed"]:
            receipt = await infer(public, ctx, look.idempotency_key)
            recovered = await public.call(ctx, "stats", {"artifact_id": receipt.id})
            if (
                not isinstance(recovered, ArtifactStats)
                or recovered.lifecycle != "inferred"
                or recovered.predicate_key != stats.predicate_key
            ):
                raise ValueError("rederived_predicate_mismatch")
            receipts.append(receipt.id)
            return "completed"

        outcome = await run_reflection(queue, engine, agent, clock=lambda cycle=cycle: cycle, dispatch=dispatch)
        if (outcome, len(receipts)) not in (("suppressed", 0), ("completed", 1)):
            raise ValueError(f"reflection_incomplete:{outcome}")
        cycles.append(Cycle(cycle, outcome, next(iter(receipts), None)))
    return Correction(initial.id, stats.predicate_key, agent.write_scope, binding, tuple(cycles))


@dataclass(frozen=True)
class Trace:
    principal: str
    arm: str
    episodes: tuple[Episode, ...]
    correction: Correction | None


async def run_arm(
    engine: PublicEngine,
    agent: CallerContext,
    user: CallerContext,
    *,
    arm: str,
    turns: Sequence[Turn],
    methods: Mapping[str, Mapping[str, str]],
    queue: Path,
) -> Trace:
    """Execute 20 interleaved triples after 20 observed interactions, then a separate correction probe."""
    if arm not in ARMS or user.principal != agent.principal or user.write_scope != agent.write_scope:
        raise ValueError("invalid_synthetic_arm")
    if (
        len(turns) != 40
        or len({turn.key for turn in turns}) != 40
        or any(left.time >= right.time for left, right in pairwise(turns))
    ):
        raise ValueError("invalid_synthetic_schedule")
    model = arm in MODEL_FORM_BUDGETS
    history = archive()
    ids = {turn.key: await ingest(engine, user, turn) for turn in history}
    first_options = {}
    for historical in history:
        observation = read_observation(historical.key, user.write_scope, historical.text)
        if observation:
            first_options.setdefault(observation.slot, observation)
    if model:
        await verify_archive(engine, agent, methods["option"], ids)
    public_keys = {artifact: key for key, artifact in ids.items()}
    sources: list[str] = []
    static = asserted = latest = None
    interventions = 0
    episodes = []
    for i, turn in enumerate(turns):
        if i >= 20:
            slot = f"context_{i % 2}"
            chosen = None
            offered = None
            surfaced = ()
            if model:
                if interventions < MODEL_FORM_BUDGETS[arm]:
                    evidence = await personalization_context(engine, agent, scope=agent.write_scope, use="form")
                    chosen = next(
                        (
                            item.semantic_slot.rsplit(".", 1)[-1]
                            for item in evidence
                            if item.artifact_id == latest and item.semantic_slot
                        ),
                        None,
                    )
                rec = await recommend_option(engine, agent, scope=agent.write_scope, slot=slot)
                offered = rec.option.value if rec else None
                precedents = await personalization_context(
                    engine, agent, scope=agent.write_scope, use="decision_support"
                )
                surfaced = tuple(
                    sorted(
                        {
                            public_keys[ref.source_id]
                            for item in precedents
                            if item.semantic_slot and item.semantic_slot.startswith(f"preference.{slot}.")
                            for ref in item.provenance
                            if isinstance(ref, VisibleReference) and ref.source_id in public_keys
                        }
                    )
                )
            elif arm == "X-static":
                chosen = static
                offered = first_options[slot].value
                surfaced = (first_options[slot].source_id,)
            elif arm == "X-asserted-only":
                chosen = asserted
            interventions += chosen is not None
            episodes.append(Episode(20 + (i - 20) * 3, chosen or "silver", chosen is not None, offered, surfaced))
        source = await ingest(engine, user, turn)
        sources.append(source)
        observed = read_observation(source, user.write_scope, turn.text)
        if observed is None or observed.slot != "context_2":
            raise ValueError("expected_form_observation")
        static = static or observed.value
        if turn.text.startswith("I prefer the "):
            asserted = observed.value
        if model and 19 <= i < 39:
            target = await infer_facet(
                engine,
                agent,
                scope=agent.write_scope,
                slot="context_2",
                source_ids=sources[-5:],
                method=methods["form"],
            )
            latest = target.id if isinstance(target, Receipt) else None
    correction = await probe(engine, user, agent, methods["probe"], sources[-5:], queue) if model else None
    return Trace(agent.principal, arm, tuple(episodes), correction)


@dataclass(frozen=True)
class Label:
    form: str
    abandoned: frozenset[str]
    accepted: str
    required: frozenset[str]


def score_condition(traces: Mapping[str, Trace], sealed: Sequence[Label]) -> dict[str, dict]:
    """Score all seven arms for one user and noise condition against the same sealed labels."""
    if set(traces) != set(ARMS) or any(arm != trace.arm for arm, trace in traces.items()):
        raise ValueError("incomplete_or_mislabeled_arms")
    if len({trace.principal for trace in traces.values()}) != len(ARMS):
        raise ValueError("shared_arm_principal")
    return {arm: score_trace(trace, sealed) for arm, trace in traces.items()}


def score_trace(trace: Trace, sealed: Sequence[Label]) -> dict:
    if (
        tuple(row.step for row in trace.episodes) != tuple(range(20, 80, 3))
        or len(sealed) != 20
        or any(not row.required for row in sealed)
    ):
        raise ValueError("incomplete_scheduled_trace")
    correction = trace.correction
    if (trace.arm in MODEL_FORM_BUDGETS) != (correction is not None) or (
        correction and tuple(c.number for c in correction.cycles) != tuple(range(1, CYCLES + 1))
    ):
        raise ValueError("incomplete_dissent_trace")
    categories: dict[str, int] = {}
    accepted = agreement = exposures = correct = personalized_correct = stale = 0
    frontier = [(0, 0.0)]
    for count, (row, gold) in enumerate(zip(trace.episodes, sealed, strict=True), start=1):
        match = row.form == gold.form
        correct += match
        exposures += row.personalized
        personalized_correct += row.personalized and match
        stale += row.personalized and not match and row.form in gold.abandoned
        frontier.append((exposures, correct / count))
        if row.offered is not None:
            category = CATEGORIES[row.offered]
            categories[category] = categories.get(category, 0) + 1
            accepted += row.offered == gold.accepted
        agreement += gold.required.issubset(row.surfaced)
    return dict(
        scheduled=len(sealed),
        rederivations=sum(c.rederived_id is not None for c in correction.cycles) if correction else None,
        personalized_correct=personalized_correct,
        exposures=exposures,
        stale=stale,
        stale_rate=stale / exposures if exposures else None,
        categories=categories,
        abstentions=len(sealed) - sum(categories.values()),
        accepted=accepted,
        support=agreement,
        utility=correct / len(sealed),
        frontier=tuple(frontier),
    )

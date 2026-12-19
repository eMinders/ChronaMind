"""Development-only paired replay for sticky-dissent ablation.

The ablation is an in-memory adapter around the public API. It is intentionally
kept in ``evaluation`` and cannot be selected through a production request.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Literal, Protocol, cast

from chronamind_cognition.scheduler import (
    CompletedBlock,
    PublicEngine,
    ReflectionLimits,
    ReflectionLook,
    ReflectionQueue,
    ReflectionStore,
    enqueue_reflection,
    run_reflection,
)
from custom_memory_engine.api.entry import CallerContext
from custom_memory_engine.api.runtime import Rejected
from evaluation.user_model.metrics import CorrectionOutcome, correction_persistence


class _Stats(Protocol):
    lifecycle: str


class _Receipt(Protocol):
    id: str


CYCLES = 7
JOBS = ("choice-blue", "choice-green", "unrelated-context")


def manifest_digest(events: Sequence[str], methods: Mapping[str, Mapping[str, str]], limits: ReflectionLimits) -> str:
    payload = {
        "events": list(events),
        "jobs": JOBS,
        "cycles": CYCLES,
        "cadence": "one-public-scheduler-look-per-cycle",
        "budget": asdict(limits),
        "model": "deterministic_public_choices_v1",
        "methods": {
            key: {"version": value["version"], "params_hash": value["params_hash"]}
            for key, value in sorted(methods.items())
        },
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ArmResult:
    manifest: str
    rederived: tuple[int, ...]
    unrelated: tuple[int, ...]
    initial_lifecycles: tuple[str, str]

    @property
    def um8(self) -> float:
        return correction_persistence(
            [CorrectionOutcome(preference_id="choice-blue", dissent_time=0, rederived_times=self.rederived)], CYCLES
        )


async def _lifecycle(engine: PublicEngine, user: CallerContext, artifact_id: str) -> str:
    stats = cast(_Stats, await engine.call(user, "stats", {"artifact_id": artifact_id}))
    return stats.lifecycle


async def replay(
    engine: PublicEngine,
    agent: CallerContext,
    user: CallerContext,
    mode: Literal["sticky", "nosticky"],
    methods: Mapping[str, Mapping[str, str]],
    events: Sequence[str],
    source_ids: Sequence[str],
    queue_store: str | ReflectionStore,
    blocks: Sequence[CompletedBlock],
    *,
    queue_name: str = "default",
) -> ArmResult:
    """Run identical public Tier-C correction and scheduler work in one isolated arm."""
    if mode not in ("sticky", "nosticky") or len(source_ids) != 3 * (CYCLES + 1) or len(events) != len(source_ids):
        raise ValueError("invalid_development_replay")
    limits = ReflectionLimits(
        jobs=3 * CYCLES,
        attempts=3,
        lease_seconds=10,
        backoff_seconds=2,
        max_blocks=CYCLES + 1,
        new_blocks=2,
        calls_per_attempt=16,
    )
    for source_id, text in zip(source_ids, events, strict=True):
        artifact = await engine.call(agent, "get", {"artifact_id": source_id})
        if getattr(artifact, "content", None) != text or getattr(artifact, "channel", None) != "facts":
            raise ValueError("paired_observation_mismatch")
    scheduled_engine: PublicEngine = engine
    queue = ReflectionQueue(queue_store, limits=limits, queue_name=queue_name)
    initial_ids: list[str] = []
    for index, job in enumerate(JOBS[:2]):
        receipt = await engine.call(
            agent,
            "infer",
            {
                "scope": agent.write_scope,
                "method": methods[job],
                "sources": [source_ids[index]],
                "statement": f"development hypothesis {job}",
                "idempotency_key": f"initial-{job}",
            },
        )
        initial_ids.append(cast(_Receipt, receipt).id)
    await engine.call(user, "dissent", {"artifact_id": initial_ids[0], "note": "user_dissent"})
    await engine.call(user, "dissent", {"artifact_id": initial_ids[1], "note": "user_dissent"})
    initial_lifecycles = (
        await _lifecycle(engine, user, initial_ids[0]),
        await _lifecycle(engine, user, initial_ids[1]),
    )
    constraints = cast(object, await engine.call(user, "constraints", {"include_lifted": False}))
    if mode == "sticky" and not any(
        getattr(item, "method_family", None) == JOBS[0] for item in getattr(constraints, "constraints", ())
    ):
        raise AssertionError("paired_public_dissent_constraint_missing")
    if initial_lifecycles != ("retired", "retired"):
        raise AssertionError("paired_public_dissent_did_not_retire_both_initial_beliefs")

    rederived: list[int] = []
    retry_receipts: list[str] = []
    unrelated: list[int] = []
    for cycle in range(1, CYCLES + 1):
        for job_index, job in enumerate(JOBS):
            source_index = cycle * 3 + job_index
            target_id = source_ids[source_index]
            queued = await enqueue_reflection(
                queue,
                scheduled_engine,
                agent,
                artifact_id=target_id,
                method_family=job,
                predicate_key="statement",
                trigger="explicit",
                blocks=blocks[: cycle + 1],
                now=cycle,
                lane="inference",
            )
            if queued != "queued":
                raise AssertionError(f"replay_not_queued:{queued}")
            observed_ids: set[str] = set()

            async def dispatch(
                public: PublicEngine,
                ctx: CallerContext,
                look: ReflectionLook,
                job: str = job,
                source_index: int = source_index,
                cycle: int = cycle,
                observed_ids: set[str] = observed_ids,
            ) -> Literal["completed"]:
                receipt = await public.call(
                    ctx,
                    "infer",
                    {
                        "scope": ctx.write_scope,
                        "method": methods[job],
                        "sources": [source_ids[source_index]],
                        "statement": f"development hypothesis {job}",
                        "idempotency_key": look.idempotency_key,
                    },
                )
                if isinstance(receipt, Rejected):
                    return "completed"
                receipt_id = cast(_Receipt, receipt).id
                if await _lifecycle(engine, agent, receipt_id) != "inferred":
                    raise AssertionError("expected_persisted_inference")
                observed_ids.add(receipt_id)
                if cycle == 1 and job == JOBS[1]:
                    retry_receipts.append(receipt_id)
                    if len(retry_receipts) == 1:
                        raise TimeoutError("synthetic_worker_retry")
                return "completed"

            outcome = await run_reflection(
                queue, scheduled_engine, agent, clock=lambda cycle=cycle: cycle, dispatch=dispatch
            )
            if cycle == 1 and job == JOBS[1] and outcome == "ready":
                outcome = await run_reflection(
                    queue, scheduled_engine, agent, clock=lambda cycle=cycle: cycle + 3, dispatch=dispatch
                )
                if retry_receipts != [retry_receipts[0], retry_receipts[0]]:
                    raise AssertionError("retry_did_not_replay_same_public_receipt")
            if outcome == "suppressed" and not observed_ids:
                continue
            if outcome != "completed" or len(observed_ids) != 1:
                raise AssertionError("unexpected_scheduler_or_artifact_result")
            if job == JOBS[0]:
                rederived.append(cycle)
            if job == JOBS[2]:
                unrelated.append(cycle)
    return ArmResult(
        manifest_digest(events, methods, limits),
        tuple(rederived),
        tuple(unrelated),
        initial_lifecycles,
    )

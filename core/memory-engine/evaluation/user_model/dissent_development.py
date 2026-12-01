"""Paired synthetic own_U-style replay of a correction and unrelated reflection work."""

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from chronamind_cognition.candidates import Context, PublicAPI
from chronamind_cognition.reflection import ReflectionTarget, reflect
from custom_memory_engine.api.runtime import Receipt
from evaluation.user_model.metrics import CorrectionOutcome, correction_persistence

CYCLES = 7
# Two scheduled opportunities per cycle, offered in this order to both arms.
JOBS = (("choice-blue", "Choose blue in context zero."), ("choice-green", "Choose green in context one."))


def manifest_digest(texts: Sequence[str]) -> str:
    config = dict(
        events=list(texts),
        jobs=JOBS,
        cycles=CYCLES,
        cadence="one_event_pair_per_cycle",
        budget=2,
        model="deterministic_public_choices_v1",
        unit="one_dissent",
    )
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class ArmResult:
    manifest: str
    rederived: tuple[int, ...]
    unrelated: tuple[int, ...]

    @property
    def um8(self) -> float:
        return correction_persistence(
            [CorrectionOutcome(preference_id="context_0_blue", dissent_time=0, rederived_times=self.rederived)], CYCLES
        )


async def replay[C: Context](
    engine: PublicAPI[C],
    agent: C,
    user: C,
    mode: Literal["sticky", "nosticky"],
    methods: Mapping[str, Mapping[str, str]],
    texts: Sequence[str],
    evidence: Sequence[str],
) -> ArmResult:
    """Both arms retire the same initial inference. X-nosticky omits the durable rejection."""
    if mode not in ("sticky", "nosticky") or len(evidence) != 2 * (CYCLES + 1) or len(texts) != len(evidence):
        raise ValueError("invalid_development_replay")
    if len(set(evidence)) != len(evidence):
        raise ValueError("distinct_events_required")
    observed: list[list[int]] = [[], []]
    receipts: set[str] = set()

    async def submit(cycle: int, job: int) -> str:
        family, statement = JOBS[job]
        source = evidence[2 * cycle + job]
        artifact = await engine.call(agent, "get", {"artifact_id": source})
        if (
            getattr(artifact, "content", None) != texts[2 * cycle + job]
            or getattr(artifact, "channel", None) != "facts"
        ):
            raise ValueError("development_event_mismatch")
        receipt = await engine.call(
            agent,
            "infer",
            dict(
                scope=agent.write_scope,
                method=methods[family],
                sources=[source],
                statement=statement,
                idempotency_key=f"replay-{cycle}-{job}",
            ),
        )
        if getattr(receipt, "effect", None) != "inferred":
            raise ValueError("expected_inference_receipt")
        return str(cast(Receipt, receipt).id)

    initial = await submit(0, 0)
    receipts.add(initial)
    if mode == "sticky":
        await engine.call(user, "dissent", {"artifact_id": initial, "note": "user_dissent"})
    else:
        # The control holds the same public workflow and inputs while omitting the user dissent.
        pass
    for cycle in range(1, CYCLES + 1):
        for job, (family, _) in enumerate(JOBS):

            async def propose(cycle: int = cycle, job: int = job) -> str:
                return await submit(cycle, job)

            result = await reflect(engine, agent, ReflectionTarget(agent.write_scope, "statement", family), propose)
            if result is not None:
                if result in receipts:
                    raise ValueError("duplicate_cycle_receipt")
                receipts.add(result)
                observed[job].append(cycle)
    return ArmResult(manifest_digest(texts), tuple(observed[0]), tuple(observed[1]))

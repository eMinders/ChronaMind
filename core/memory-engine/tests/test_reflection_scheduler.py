"""Synthetic scheduler replay using the real Tier-B entry point and in-memory engine handlers."""

from __future__ import annotations

import asyncio
import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Literal

import httpx
import pytest

from chronamind_cognition.accounting import ReflectionMeter
from chronamind_cognition.scheduler import (
    CompletedBlock,
    InMemoryReflectionStore,
    PublicEngine,
    ReflectionLimits,
    ReflectionLook,
    ReflectionQueue,
    ReflectionTarget,
    Trigger,
    run_reflection,
)
from custom_memory_engine.api.entry import Call, CallerContext, Engine, EntryError
from custom_memory_engine.integrations.attempts import post
from custom_memory_engine.soundness.blocks import block_history
from evaluation.stats.scheduler import lifetime_failure_upper
from tests.test_api_entry import KNOWN, Methods, Resolver, ctx

LIMITS = ReflectionLimits(4, 3, 10, 2, 128, 2)
TARGET = ReflectionTarget("a1", "family", "statement", 0, 4)
BLOCKS = tuple(CompletedBlock(hashlib.sha256(str(i).encode()).hexdigest(), False) for i in range(128))
ALICE = ctx("B")
BOB = ctx("B", principal="bob", write_scope="/u/bob/")


def test_volume_and_immutable_history_cannot_be_bypassed_by_another_trigger(tmp_path: Path) -> None:
    # SQLite file paths are rejected: ReflectionQueue requires a PostgreSQL DSN or ReflectionStore (`V2-D144`).
    with pytest.raises(ValueError, match="postgres_dsn_required"):
        ReflectionQueue(tmp_path / "queue", LIMITS)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="postgres_dsn_required"):
        ReflectionQueue("sqlite:///tmp/queue.db", LIMITS)

    store = InMemoryReflectionStore()
    queue = ReflectionQueue(store, LIMITS)
    assert queue.enqueue(ALICE, TARGET, "new_data", BLOCKS[:1], now=0) == "below_volume"
    assert queue.enqueue(ALICE, TARGET, "new_data", BLOCKS[:2], now=0) == "queued"
    assert queue.enqueue(ALICE, TARGET, "explicit", BLOCKS[:2], now=0) == "duplicate"
    assert queue.enqueue(ALICE, TARGET, "explicit", BLOCKS[1:4], now=0) == "history_changed"
    assert queue.enqueue(ALICE, TARGET, "explicit", BLOCKS[:1], now=0) == "history_changed"
    with pytest.raises(ValueError):
        queue.enqueue(ALICE, TARGET, "explicit", [BLOCKS[0]] * 2, now=0)
    assert (
        queue.enqueue(ALICE, TARGET, "explicit", [replace(BLOCKS[0], failed=True), *BLOCKS[1:3]], now=0)
        == "history_changed"
    )
    for n in (3, 4, 5):
        assert queue.enqueue(ALICE, TARGET, "explicit", BLOCKS[:n], now=0) == "queued"
    assert queue.enqueue(ALICE, TARGET, "explicit", BLOCKS[:6], now=0) == "budget_exhausted"
    assert queue.enqueue(BOB, TARGET, "explicit", BLOCKS[:6], now=0) == "queued"
    with pytest.raises(ValueError, match="configuration_changed"):
        ReflectionQueue(store, replace(LIMITS, jobs=20))


def test_worker_crashes_preserve_leases_attempt_budget_and_the_original_effect_key() -> None:
    store = InMemoryReflectionStore()
    queue = ReflectionQueue(store, LIMITS)
    queue.enqueue(ALICE, TARGET, "explicit", BLOCKS[:1], now=0)
    with ThreadPoolExecutor(max_workers=4) as pool:
        leases = list(pool.map(lambda _: queue.claim(ALICE, now=0), range(4)))
    (first,) = [lease for lease in leases if lease]
    assert queue.claim(BOB, now=10) is None
    queue = ReflectionQueue(store, LIMITS)
    assert queue.claim(ALICE, now=9) is None
    second = queue.claim(ALICE, now=10)
    assert second is not None and second == replace(first, attempt=2)
    assert queue.finish(ALICE, first, "completed", now=10) == "lease_lost"
    assert queue.finish(BOB, second, "completed", now=10) == "lease_lost"
    assert queue.finish(ALICE, second, "retry", now=11) == "ready"
    assert queue.claim(ALICE, now=14) is None
    third = queue.claim(ALICE, now=15)
    assert third is not None and third == replace(first, attempt=3)
    assert queue.claim(ALICE, now=25) is None
    assert queue.finish(ALICE, third, "completed", now=25) == "lease_lost"
    with pytest.raises(ValueError, match="tier_b_required"):
        queue.claim(ctx("C", admin=True), now=25)


async def test_unavailable_queue_cannot_dispatch_a_job() -> None:
    store = InMemoryReflectionStore()
    queue = ReflectionQueue(store, LIMITS)
    queue.enqueue(ALICE, TARGET, "explicit", BLOCKS[:1], now=0)
    store.available = False
    engine = Engine(resolver=Resolver(KNOWN), methods=Methods())

    async def dispatch(public: PublicEngine, ctx: CallerContext, look: ReflectionLook) -> Literal["completed"]:
        pytest.fail("unavailable queue dispatched")

    assert await run_reflection(queue, engine, ALICE, clock=lambda: 0, dispatch=dispatch) == "queue_failure"


@pytest.mark.parametrize("invalid", [-1, True, 0.5, "1", 2**63])
def test_a_fence_requires_a_nonnegative_bigint(invalid: object) -> None:
    with pytest.raises(EntryError) as exc:
        replace(ALICE, expected_deletion_epoch=invalid)  # type: ignore[arg-type]
    assert (exc.value.code, exc.value.detail) == ("validation_error", "invalid_expected_deletion_epoch")


@pytest.mark.parametrize("n", [1, 5, 128])
def test_every_block_count_uses_the_declared_lifetime_limit(n: int) -> None:
    for failed in range(n + 1):
        look = ReflectionLook("key", "explicit", TARGET, n, 1, failed)
        assert look.confidence_lower == pytest.approx(1 - lifetime_failure_upper(failed, n), abs=1e-14)
    with pytest.raises(ValueError):
        _ = ReflectionLook("key", "explicit", TARGET, n, 1, n + 1).confidence_lower


@pytest.mark.parametrize(
    ("trigger", "scenario", "result"),
    [
        ("explicit", "clean", "completed"),
        ("new_data", "clean", "completed"),
        ("staleness", "changed", "completed"),
        ("staleness", "expired", "completed"),
        ("staleness", "expired_non_verification", "obsolete"),
        ("staleness", "clean", "obsolete"),
        ("contradiction", "conflict", "completed"),
        ("contradiction", "clean", "obsolete"),
        ("explicit", "changed", "obsolete"),
        ("explicit", "epoch", "obsolete"),
        ("explicit", "generation", "obsolete"),
        ("explicit", "expired", "obsolete"),
        ("explicit", "retired", "obsolete"),
        ("explicit", "dissent", "suppressed"),
        ("explicit", "other_family", "completed"),
        ("explicit", "foreign", "suppressed"),
        ("explicit", "malformed", "invalid"),
        ("explicit", "underpowered", "suppressed"),
        ("explicit", "enough_blocks", "completed"),
        ("explicit", "infer", "completed"),
        ("explicit", "refute", "completed"),
        ("explicit", "call_budget", "suppressed"),
        ("explicit", "wrong_caller", "suppressed"),
        ("explicit", "bad_dispatch", "invalid"),
        ("explicit", "provider_failure", "ready"),
    ],
)
async def test_development_trigger_reads_current_public_state_before_dispatch(
    trigger: Trigger, scenario: str, result: str
) -> None:
    queue = ReflectionQueue(InMemoryReflectionStore(), LIMITS)
    target = replace(TARGET, artifact_id="bobs") if scenario == "foreign" else TARGET
    if scenario == "expired_non_verification":
        target = replace(target, lane="inference")
    if scenario in {"underpowered", "enough_blocks"}:
        target = replace(TARGET, artifact_id="inferred-1")
    queue.enqueue(ALICE, target, trigger, BLOCKS if scenario == "enough_blocks" else BLOCKS[:2], now=0)
    calls: list[str] = []

    async def handler(call: Call) -> object:
        calls.append(call.operation.name)
        if call.operation.name in {"infer", "verify", "refute"}:
            blocks = (len(BLOCKS), sum(block.failed for block in BLOCKS)) if call.operation.name == "verify" else None
            assert call.ctx == replace(
                ALICE,
                expected_deletion_epoch=target.deletion_epoch,
                expected_verification_blocks=blocks,
                expected_block_history=block_history((b.fingerprint, b.failed) for b in BLOCKS) if blocks else None,
                verification_family_limit=LIMITS.jobs if blocks is not None else None,
            )
        else:
            assert call.ctx is ALICE
        if call.operation.name == "constraints":
            assert call.arguments == {"include_lifted": False}
            binding = dict(
                scope_path=ALICE.write_scope,
                method_family="family" if scenario == "dissent" else "other",
                predicate_key="statement",
            )
            return {"constraints": (binding,) if scenario in {"dissent", "other_family"} else ()}
        if call.operation.name == "get":
            return dict(
                artifact_id=target.artifact_id,
                scope_path=ALICE.write_scope,
                channel="conflicts" if scenario == "conflict" else "facts",
            )
        return dict(
            artifact_id=target.artifact_id,
            deletion_epoch=int(scenario == "epoch"),
            evidence_generation=5 if scenario == "generation" else 4,
            lifecycle="retired" if scenario == "retired" else "asserted",
            staleness=dict(
                expired=scenario in {"expired", "expired_non_verification"},
                closure_changed=scenario == "changed",
                method_changed=False,
                source_retired=False,
                support_below_threshold="false" if scenario == "malformed" else False,
            ),
        )

    engine = Engine(
        resolver=Resolver(KNOWN),
        methods=Methods(),
        handlers={op: handler for op in ("constraints", "get", "stats", "infer", "verify", "refute")},
    )

    async def dispatch(
        public: PublicEngine, caller: CallerContext, look: ReflectionLook
    ) -> Literal["completed", "suppressed"]:
        assert caller == ALICE and look.target == target
        if scenario in {"underpowered", "enough_blocks"}:
            await public.call(
                caller, "verify", {"artifact_id": target.artifact_id, "verification": {"outcome": "verified"}}
            )
        if scenario == "infer":
            await public.call(
                caller,
                "infer",
                {
                    "scope": caller.write_scope,
                    "idempotency_key": look.idempotency_key,
                    "sources": [target.artifact_id],
                    "method": {"id": "m", "version": "1", "params_hash": "hash"},
                },
            )
        if scenario == "refute":
            await public.call(
                replace(caller, expected_deletion_epoch=target.deletion_epoch),
                "refute",
                {"artifact_id": target.artifact_id, "counter_evidence": [{"type": "turn", "ref": "t"}]},
            )
        if scenario == "call_budget":
            for _ in range(LIMITS.calls_per_attempt):
                await public.call(caller, "stats", {"artifact_id": target.artifact_id})
            pytest.fail("call budget exceeded")
        if scenario == "wrong_caller":
            await public.call(BOB, "stats", {"artifact_id": target.artifact_id})
            pytest.fail("foreign call reached engine")
        calls.append("dispatch")
        if scenario == "provider_failure":
            raise TimeoutError("synthetic content never appears in status")
        if scenario == "bad_dispatch":
            return "unrecognized"  # type: ignore[return-value]
        return "completed"

    assert await run_reflection(queue, engine, ALICE, clock=lambda: 0, dispatch=dispatch) == result
    assert ("dispatch" in calls) == (result == "completed" or scenario in {"provider_failure", "bad_dispatch"})
    if scenario in {"underpowered", "enough_blocks"}:
        assert ("verify" in calls) == (scenario == "enough_blocks")
    if scenario == "call_budget":
        assert len(calls) == LIMITS.calls_per_attempt
    assert calls[:1] == ["constraints"]
    if scenario in {"foreign", "dissent"}:
        assert calls == ["constraints"]
    assert await run_reflection(queue, engine, ALICE, clock=lambda: 0, dispatch=dispatch) == "idle"


async def test_cost_staging_waits_for_persistence_off_the_event_loop() -> None:
    loop_thread = threading.get_ident()
    staged = []

    def stage(batch: str, seq: int, measurement: str) -> None:
        assert threading.get_ident() != loop_thread
        staged.append(seq)

    look = ReflectionLook("key", "explicit", TARGET, 1, 1, 0)
    meter = ReflectionMeter(look, None, None, 4, stage)

    async def local() -> None:
        pass

    await meter._measure("embedding", local)
    assert staged == [1]

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200))) as client:
        await meter._measure("propose", lambda: post(client, "https://provider.invalid", {}))
    assert staged == [1, 2]


async def test_lease_cancellation_waits_for_cost_commit_before_finalization() -> None:
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    committed = threading.Event()

    def stage(batch: str, seq: int, measurement: str) -> None:
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        committed.set()

    look = ReflectionLook("key", "explicit", TARGET, 1, 1, 0)
    meter = ReflectionMeter(look, None, None, 4, stage)

    async def local() -> None:
        pass

    task = asyncio.create_task(meter._measure("embedding", local))
    try:
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert committed.is_set()

"""Bounded development reflection dispatch over the frozen Tier-B entry point.

SQLite holds only local scheduling metadata. One file is one bounded run. A caller
supplies completed, immutable development block fingerprints in canonical order.
The dispatcher must use fresh public reads, honor the look's alpha and use its key
for idempotent work. A lease can expire after a remote effect but before acknowledgement.
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict
from scipy.special import betainccinv

from custom_memory_engine.api.entry import CallerContext, EntryError
from custom_memory_engine.soundness.admission import DEFAULT_TAU_CONFIDENCE, TAIL_PROBABILITY
from custom_memory_engine.soundness.blocks import block_history
from custom_memory_engine.soundness.blocks import digest as _digest

type Trigger = Literal["new_data", "staleness", "contradiction", "explicit"]
_TRIGGERS = frozenset({"new_data", "staleness", "contradiction", "explicit"})
_DIGEST = re.compile(r"[0-9a-f]{64}")


class PublicEngine(Protocol):
    async def call(self, ctx: CallerContext, operation: str, arguments: Mapping[str, object]) -> object: ...


@dataclass(frozen=True)
class ReflectionLimits:
    jobs: int
    attempts: int
    lease_seconds: int
    backoff_seconds: int
    max_blocks: int
    new_blocks: int
    calls_per_attempt: int = 16

    def __post_init__(self) -> None:
        if any(type(v) is not int or not 1 <= v <= 1_000_000 for v in asdict(self).values()):
            raise ValueError("invalid_scheduler_limit")


@dataclass(frozen=True)
class CompletedBlock:
    """One sealed development block. A counter or undetermined opportunity marks it failed.

    For verification, use soundness.blocks.week_fingerprint with the UTC ISO year/week
    and every held-out artifact version ID in that week, in chronological block order.
    """

    fingerprint: str
    failed: bool

    def __post_init__(self) -> None:
        if (
            not isinstance(self.fingerprint, str)
            or not _DIGEST.fullmatch(self.fingerprint)
            or type(self.failed) is not bool
        ):
            raise ValueError("invalid_completed_block")


class _AttemptEngine:
    """Count public calls before they run, including retries, preflight, and failed reads."""

    def __init__(
        self,
        engine: PublicEngine,
        ctx: CallerContext,
        budget: int,
        look: ReflectionLook,
        *,
        clock: Callable[[], int],
        deadline: int,
    ) -> None:
        self._engine = engine
        self.clock = clock
        self.deadline = deadline
        self.closed = False
        self.ctx = ctx
        self.remaining = budget
        self.look = look
        self.effect_ctx = replace(ctx, expected_deletion_epoch=look.target.deletion_epoch)

    async def call(self, ctx: CallerContext, operation: str, arguments: Mapping[str, object]) -> object:
        if self.closed or self.clock() >= self.deadline:
            raise EntryError("precondition_failed")
        effect = operation in {"infer", "verify", "refute"}
        metering = operation == "cost" and ctx.cognition_events and replace(ctx, cognition_events=()) == self.ctx
        if ctx != self.ctx and not metering and not (effect and ctx == self.effect_ctx):
            raise EntryError("forbidden")
        if effect and self.ctx.expected_deletion_epoch not in (None, self.look.target.deletion_epoch):
            raise EntryError("precondition_failed")
        if self.remaining == 0:
            raise EntryError("resource_limit")
        self.remaining -= 1
        if operation not in {
            "get",
            "stats",
            "constraints",
            "query",
            "refine",
            "provenance",
            "cost",
            "infer",
            "verify",
            "refute",
        }:
            raise EntryError("forbidden")
        if self.look.trigger == "contradiction" and self.look.target.association_id is not None:
            if operation in {"infer", "verify"}:
                raise EntryError("forbidden")
            if operation == "refute":
                refs = arguments.get("counter_evidence")
                if not (
                    arguments.get("reason") == "contradiction_watcher"
                    and isinstance(refs, (list, tuple))
                    and len(refs) == 1
                    and isinstance(refs[0], Mapping)
                    and refs[0].get("association_id") == self.look.target.association_id
                ):
                    raise EntryError("forbidden")
        if operation == "infer" and (
            arguments.get("idempotency_key") != self.look.idempotency_key or arguments.get("scope") != ctx.write_scope
        ):
            raise EntryError("precondition_failed")
        if operation in {"verify", "refute"} and arguments.get("artifact_id") != self.look.target.artifact_id:
            raise EntryError("precondition_failed")
        if operation == "verify":
            record = arguments.get("verification")
            if not isinstance(record, Mapping) or (
                record.get("outcome") == "verified" and self.look.confidence_lower < DEFAULT_TAU_CONFIDENCE
            ):
                raise EntryError("precondition_failed")
        if effect:
            if await _preflight(self, self.ctx, self.look) != "dispatch":
                raise EntryError("precondition_failed")
            ctx = self.effect_ctx
            if operation == "verify":
                counts = (self.look.completed_blocks, self.look.failed_blocks)
                if ctx.expected_verification_blocks not in (None, counts) or ctx.expected_block_history not in (
                    None,
                    self.look.block_history,
                ):
                    raise EntryError("precondition_failed")
                ctx = replace(
                    ctx,
                    expected_verification_blocks=counts,
                    expected_block_history=self.look.block_history,
                    verification_family_limit=self.look.family_limit,
                )
        if self.closed or self.clock() >= self.deadline:
            raise EntryError("precondition_failed")
        return await self._engine.call(ctx, operation, arguments)


@dataclass(frozen=True)
class ReflectionTarget:
    artifact_id: str
    method_family: str
    predicate_key: str
    deletion_epoch: int
    evidence_generation: int
    association_id: str | None = None
    work_digest: str = ""
    lane: Literal["inference", "verification", "watcher", "facet"] = "verification"

    def __post_init__(self) -> None:
        if self.work_digest and not _DIGEST.fullmatch(self.work_digest):
            raise ValueError("invalid_work_digest")
        if any(
            not isinstance(v, str) or not 1 <= len(v) <= 256
            for v in (self.artifact_id, self.method_family, self.predicate_key)
        ):
            raise ValueError("invalid_reflection_target")
        if self.association_id is not None and (
            not isinstance(self.association_id, str) or not 0 < len(self.association_id.strip()) <= 256
        ):
            raise ValueError("invalid_association_id")
        if any(type(v) is not int or not 0 <= v <= 2**63 - 1 for v in (self.deletion_epoch, self.evidence_generation)):
            raise ValueError("invalid_reflection_generation")


@dataclass(frozen=True)
class ReflectionLook:
    idempotency_key: str
    trigger: Trigger
    target: ReflectionTarget
    completed_blocks: int
    attempt: int
    failed_blocks: int
    family_limit: int | None = None
    block_history: str = ""

    @property
    def tail_probability(self) -> float:
        """Declared W4 lifetime alpha spend at this deterministic completed-block count."""
        return TAIL_PROBABILITY / (self.completed_blocks * (self.completed_blocks + 1))

    @property
    def confidence_lower(self) -> float:
        """Lower bound on block success; counter or undetermined anywhere fails the block."""
        n = self.completed_blocks
        failed_blocks = self.failed_blocks
        if type(failed_blocks) is not int or not 0 <= failed_blocks <= n:
            raise ValueError("invalid_failed_blocks")
        if failed_blocks == n:
            return 0.0
        upper = float(betainccinv(failed_blocks + 1, n - failed_blocks, self.tail_probability))
        if not 0 <= upper <= 1:
            raise ValueError("invalid_lifetime_bound")
        return 1.0 - upper


def _owner(ctx: CallerContext) -> str:
    if ctx.tier != "B" or ctx.admin:
        raise ValueError("tier_b_required")
    if not ctx.write_scope.startswith(f"/u/{ctx.principal}/"):
        raise ValueError("own_scope_required")
    return _digest([ctx.principal, ctx.write_scope])


class ReflectionQueue:
    """File-backed leases and lifetime budgets shared by workers in a development run."""

    def __init__(self, path: Path, limits: ReflectionLimits) -> None:
        self.path = path
        self.limits = limits
        with self._transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY, limits TEXT NOT NULL)")
            config = json.dumps(asdict(limits), sort_keys=True)
            db.execute("INSERT OR IGNORE INTO config VALUES (1, ?)", (config,))
            if db.execute("SELECT limits FROM config WHERE id=1").fetchone()[0] != config:
                raise ValueError("scheduler_configuration_changed")
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                key TEXT PRIMARY KEY, owner TEXT NOT NULL, family TEXT NOT NULL, blocks INTEGER NOT NULL,
                prefix TEXT NOT NULL, failed INTEGER NOT NULL, target TEXT NOT NULL, trigger TEXT NOT NULL,
                attempts INTEGER NOT NULL,
                due INTEGER NOT NULL, state TEXT NOT NULL, UNIQUE(owner, family, blocks))""")
            db.execute("CREATE INDEX IF NOT EXISTS ready ON jobs(owner, state, due)")
            db.execute("""CREATE TABLE IF NOT EXISTS pending_cost (
                owner TEXT NOT NULL, work TEXT NOT NULL, batch TEXT NOT NULL, seq INTEGER NOT NULL,
                measurement TEXT NOT NULL CHECK(length(measurement)<=2048), PRIMARY KEY(batch, seq))""")
            db.execute("CREATE INDEX IF NOT EXISTS cost_by_work ON pending_cost(owner, work, batch, seq)")

    def stage_cost(self, ctx: CallerContext, look: ReflectionLook, batch: str, seq: int, measurement: str) -> None:
        with self._transaction() as db:
            db.execute(
                "INSERT INTO pending_cost VALUES (?, ?, ?, ?, ?)",
                (_owner(ctx), look.target.work_digest, batch, seq, measurement),
            )

    def cost_batch(self, ctx: CallerContext, work: str) -> list[tuple[str, int, str]]:
        with self._transaction() as db:
            return db.execute(
                "SELECT batch, seq, measurement FROM pending_cost WHERE owner=? AND work=? "
                "AND batch=(SELECT min(batch) FROM pending_cost WHERE owner=? AND work=?) "
                "ORDER BY seq LIMIT 121",
                (_owner(ctx), work, _owner(ctx), work),
            ).fetchall()

    def acknowledge_cost(self, ctx: CallerContext, work: str, batch: str, last_seq: int) -> None:
        with self._transaction() as db:
            db.execute(
                "DELETE FROM pending_cost WHERE owner=? AND work=? AND batch=? AND seq<=?",
                (_owner(ctx), work, batch, last_seq),
            )

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path)
        try:
            db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    def enqueue(
        self,
        ctx: CallerContext,
        target: ReflectionTarget,
        trigger: Trigger,
        blocks: Sequence[CompletedBlock],
        *,
        now: int,
    ) -> str:
        """Reserve a single look on an append-only block history, independent of trigger and retry."""
        owner = _owner(ctx)
        n = len(blocks)
        if trigger not in _TRIGGERS or not 1 <= n <= self.limits.max_blocks:
            raise ValueError("invalid_reflection_look")
        blocks = tuple(blocks)
        if any(not isinstance(b, CompletedBlock) for b in blocks) or len({b.fingerprint for b in blocks}) != n:
            raise ValueError("invalid_block_history")
        fingerprints = tuple((b.fingerprint, b.failed) for b in blocks)
        family_parts = [target.method_family, target.predicate_key]
        if target.lane != "verification":
            family_parts.append(target.lane)
        if target.lane == "watcher" and target.association_id:
            family_parts.append(target.association_id)
        family = _digest(family_parts)
        key = _digest([owner, family, str(n)])
        with self._transaction() as db:
            last = db.execute(
                "SELECT blocks, prefix FROM jobs WHERE owner=? AND family=? ORDER BY blocks DESC LIMIT 1",
                (owner, family),
            ).fetchone()
            previous = last[0] if last else 0
            if last and (n < previous or block_history(fingerprints[:previous]) != last[1]):
                return "history_changed"
            if n == previous:
                return "duplicate"
            if trigger == "new_data" and n - previous < self.limits.new_blocks:
                return "below_volume"
            if db.execute("SELECT count(*) FROM jobs WHERE owner=?", (owner,)).fetchone()[0] >= self.limits.jobs:
                return "budget_exhausted"
            db.execute(
                "INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 'ready')",
                (
                    key,
                    owner,
                    family,
                    n,
                    block_history(fingerprints),
                    sum(b.failed for b in blocks),
                    json.dumps(asdict(target)),
                    trigger,
                    now,
                ),
            )
        return "queued"

    def claim(self, ctx: CallerContext, *, now: int, work_digest: str | None = None) -> ReflectionLook | None:
        owner = _owner(ctx)
        with self._transaction() as db:
            db.execute(
                "UPDATE jobs SET state='exhausted', target='' WHERE owner=? "
                "AND state='leased' AND due<=? AND attempts>=?",
                (owner, now, self.limits.attempts),
            )
            row = db.execute(
                "SELECT key, trigger, target, blocks, attempts, failed, prefix FROM jobs WHERE owner=? "
                "AND state IN ('ready','leased') AND due<=? "
                "AND COALESCE(json_extract(target, '$.work_digest'), '')=? ORDER BY due, rowid LIMIT 1",
                (owner, now, work_digest or ""),
            ).fetchone()
            if row is None:
                return None
            db.execute(
                "UPDATE jobs SET state='leased', attempts=attempts+1, due=? WHERE key=?",
                (now + self.limits.lease_seconds, row[0]),
            )
            return ReflectionLook(
                row[0],
                row[1],
                ReflectionTarget(**json.loads(row[2])),
                row[3],
                row[4] + 1,
                row[5],
                self.limits.jobs,
                row[6],
            )

    def pending(self, ctx: CallerContext, work_digest: str) -> str | None:
        """Report a matching reservation which is waiting for backoff or lease expiry."""
        with self._transaction() as db:
            row = db.execute(
                "SELECT state FROM jobs WHERE owner=? AND state IN ('ready','leased') "
                "AND json_extract(target, '$.work_digest')=? LIMIT 1",
                (_owner(ctx), work_digest),
            ).fetchone()
        return row[0] if row else None

    def finish(
        self,
        ctx: CallerContext,
        look: ReflectionLook,
        outcome: str,
        *,
        now: int,
        final_cost: tuple[str, int, str] | None = None,
    ) -> str:
        """Fence late completions by owner and attempt. Unknown outcomes are terminal."""
        owner = _owner(ctx)
        state = outcome if outcome in {"completed", "suppressed", "obsolete", "invalid", "retry"} else "invalid"
        due = now
        if state == "retry":
            if look.attempt >= self.limits.attempts:
                state = "exhausted"
            else:
                state = "ready"
                due += self.limits.backoff_seconds * (2 ** min(look.attempt - 1, 10))
        with self._transaction() as db:
            if final_cost is not None:
                db.execute(
                    "INSERT INTO pending_cost VALUES (?, ?, ?, ?, ?)", (owner, look.target.work_digest, *final_cost)
                )
            changed = db.execute(
                "UPDATE jobs SET state=?, due=?, target=CASE WHEN ?='ready' THEN target ELSE '' END "
                "WHERE key=? AND owner=? AND state='leased' AND attempts=? AND due>?",
                (state, due, state, look.idempotency_key, owner, look.attempt, now),
            ).rowcount
        return state if changed else "lease_lost"


class _PublicResult(BaseModel):
    model_config = ConfigDict(strict=True, from_attributes=True)


class _Binding(_PublicResult):
    scope_path: str
    method_family: str
    predicate_key: str


class _Constraints(_PublicResult):
    constraints: tuple[_Binding, ...]


class _Artifact(_PublicResult):
    artifact_id: str
    scope_path: str
    channel: Literal["facts", "hypotheses", "procedures", "conflicts", "none"]


class _Staleness(_PublicResult):
    expired: bool
    closure_changed: bool
    source_retired: bool
    method_changed: bool
    support_below_threshold: bool


class _Stats(_PublicResult):
    artifact_id: str
    deletion_epoch: int
    evidence_generation: int
    method_family: str | None = None
    predicate_key: str | None = None
    lifecycle: Literal["asserted", "observed", "inferred", "contested", "retired"]
    staleness: _Staleness


async def enqueue_reflection(
    queue: ReflectionQueue,
    engine: PublicEngine,
    ctx: CallerContext,
    *,
    artifact_id: str,
    method_family: str,
    predicate_key: str,
    trigger: Trigger,
    blocks: Sequence[CompletedBlock],
    now: int,
    work_digest: str = "",
    lane: Literal["inference", "verification", "watcher", "facet"] = "verification",
    association_id: str | None = None,
) -> str:
    """Capture the caller's public watermark when accepting the trigger. Store no artifact content."""
    _owner(ctx)
    try:
        stats = _Stats.model_validate(await engine.call(ctx, "stats", {"artifact_id": artifact_id}))
        if stats.artifact_id != artifact_id:
            return "invalid"
        if (
            work_digest
            and lane == "verification"
            and (stats.method_family, stats.predicate_key) != (method_family, predicate_key)
        ):
            return "invalid"
        target = ReflectionTarget(
            artifact_id,
            method_family,
            predicate_key,
            stats.deletion_epoch,
            stats.evidence_generation,
            association_id=association_id,
            work_digest=work_digest,
            lane=lane,
        )
        return await asyncio.to_thread(queue.enqueue, ctx, target, trigger, blocks, now=now)
    except EntryError:
        return "suppressed"
    except sqlite3.Error:
        return "queue_failure"
    except (ValueError, TypeError):
        return "invalid"


async def _preflight(engine: PublicEngine, ctx: CallerContext, look: ReflectionLook) -> str:
    target = look.target
    constraints = await engine.call(ctx, "constraints", {"include_lifted": False})
    for binding in _Constraints.model_validate(constraints).constraints:
        if (binding.scope_path, binding.method_family, binding.predicate_key) == (
            ctx.write_scope,
            target.method_family,
            target.predicate_key,
        ):
            return "suppressed"
    args = {"artifact_id": target.artifact_id}
    artifact = _Artifact.model_validate(await engine.call(ctx, "get", args))
    stats = _Stats.model_validate(await engine.call(ctx, "stats", args))
    if (
        artifact.artifact_id != target.artifact_id
        or stats.artifact_id != target.artifact_id
        or artifact.scope_path != ctx.write_scope
        or artifact.channel == "none"
    ):
        return "obsolete"
    if stats.deletion_epoch != target.deletion_epoch or stats.evidence_generation != target.evidence_generation:
        return "obsolete"
    notified_edge = look.trigger == "contradiction" and target.association_id is not None
    dedicated_reverification = target.lane == "verification" and look.trigger == "staleness"
    if stats.lifecycle == "retired" or (stats.staleness.expired and not (notified_edge or dedicated_reverification)):
        return "obsolete"
    flags = stats.staleness
    stale = any(
        (
            flags.closure_changed,
            flags.support_below_threshold,
            flags.source_retired,
            flags.method_changed,
            flags.expired,
        )
    )
    if stale and look.trigger not in {"staleness", "contradiction"}:
        return "obsolete"
    if look.trigger == "staleness" and not stale:
        return "obsolete"
    if notified_edge:
        edge = await engine.call(ctx, "stats", {"artifact_id": target.association_id})
        if not (
            getattr(edge, "association_id", None) == target.association_id
            and getattr(edge, "target_id", None) == target.artifact_id
            and getattr(edge, "eligible", False) is True
        ):
            return "obsolete"
    elif look.trigger == "contradiction" and artifact.channel != "conflicts":
        return "obsolete"
    return "dispatch"


async def run_reflection(
    queue: ReflectionQueue,
    engine: PublicEngine,
    ctx: CallerContext,
    *,
    clock: Callable[[], int],
    work_digest: str | None = None,
    final_cost: Callable[[], tuple[str, int, str] | None] | None = None,
    dispatch: Callable[[PublicEngine, CallerContext, ReflectionLook], Awaitable[Literal["completed", "suppressed"]]],
) -> str:
    """Run at most one lease. Transient failures consume a reservation even when the process crashes."""
    started = clock()
    try:
        look = await asyncio.to_thread(queue.claim, ctx, now=started, work_digest=work_digest)
    except sqlite3.Error:
        return "queue_failure"
    if look is None:
        return "idle"
    attempt_engine = _AttemptEngine(
        engine, ctx, queue.limits.calls_per_attempt, look, clock=clock, deadline=started + queue.limits.lease_seconds
    )
    try:
        async with asyncio.timeout(queue.limits.lease_seconds):
            outcome = await _preflight(attempt_engine, ctx, look)
            if outcome == "dispatch":
                result = await dispatch(attempt_engine, ctx, look)
                outcome = result if result in ("completed", "suppressed") else "invalid"
    except EntryError as exc:
        outcome = "retry" if exc.code in {"retryable_conflict", "internal_error"} else "suppressed"
    except (TimeoutError, ConnectionError):
        outcome = "retry"
    except Exception:
        outcome = "invalid"
    finally:
        attempt_engine.closed = True
    try:
        return await asyncio.to_thread(
            queue.finish, ctx, look, outcome, now=clock(), final_cost=final_cost() if final_cost else None
        )
    except sqlite3.Error:
        return "queue_failure"

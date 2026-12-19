"""Bounded development reflection dispatch over the frozen Tier-B entry point (``V2-D07``, ``V2-D144``).

PostgreSQL holds only cognition-local scheduling metadata in its own isolated schema (default ``cme_cognition``),
never touching engine tables directly. Multi-replica safety is enforced via row-level ``FOR UPDATE SKIP LOCKED``
and per-owner advisory locks. A caller supplies completed, immutable development block fingerprints in canonical
order. The dispatcher must use fresh public reads, honor the look's alpha and use its key for idempotent work.
A lease can expire after a remote effect but before acknowledgement.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal, Protocol, Self, runtime_checkable

import psycopg
from psycopg import Connection, sql
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict
from scipy.special import betainccinv

from chronamind_cognition.contracts import PublicEngine
from chronamind_cognition.contradiction_watcher import (
    InMemoryWatchStore,
    PostgresWatchStore,
    WatchJournal,
    _validate_cognition_identifiers,
    _validate_postgres_dsn,
)
from custom_memory_engine.api.entry import CallerContext, EntryError
from custom_memory_engine.soundness.admission import DEFAULT_TAU_CONFIDENCE, TAIL_PROBABILITY
from custom_memory_engine.soundness.blocks import block_history
from custom_memory_engine.soundness.blocks import digest as _digest

type Trigger = Literal["new_data", "staleness", "contradiction", "explicit"]
_TRIGGERS = frozenset({"new_data", "staleness", "contradiction", "explicit"})
_DIGEST = re.compile(r"[0-9a-f]{64}")


class ReflectionStoreError(RuntimeError):
    """Static, content-free error raised when the reflection backing store is unavailable."""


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
        """Declared lifetime alpha spend at this deterministic completed-block count."""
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


@runtime_checkable
class ReflectionStore(Protocol):
    """Atomic backing store for reflection scheduling leases, budgets, and staged cost measurements."""

    def ensure_config(self, config_json: str) -> None: ...

    def stage_cost(self, owner: str, work: str, batch: str, seq: int, measurement: str) -> None: ...

    def cost_batch(self, owner: str, work: str) -> list[tuple[str, int, str]]: ...

    def acknowledge_cost(self, owner: str, work: str, batch: str, last_seq: int) -> None: ...

    def enqueue_job(
        self,
        *,
        owner: str,
        family: str,
        key: str,
        blocks: int,
        prefix: str,
        failed: int,
        target_json: str,
        trigger: Trigger,
        now: int,
        max_jobs: int,
        new_blocks: int,
        prefix_for: Callable[[int], str],
    ) -> str: ...

    def claim_job(
        self,
        *,
        owner: str,
        now: int,
        work_digest: str,
        max_attempts: int,
        lease_seconds: int,
    ) -> tuple[str, Trigger, str, int, int, int, str] | None: ...

    def pending_job(self, *, owner: str, work_digest: str) -> str | None: ...

    def finish_job(
        self,
        *,
        owner: str,
        key: str,
        attempt: int,
        state: str,
        due: int,
        now: int,
        work_digest: str,
        final_cost: tuple[str, int, str] | None,
    ) -> str: ...

    def watch_journal(self) -> WatchJournal: ...

    def open(self) -> None: ...

    def close(self) -> None: ...


@dataclass
class _MemJob:
    key: str
    owner: str
    family: str
    blocks: int
    prefix: str
    failed: int
    target_json: str
    trigger: Trigger
    attempts: int
    due: int
    state: str
    seq: int


class InMemoryReflectionStore:
    """Thread-safe in-memory store for deterministic unit tests without PostgreSQL or SQLite files."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._config: str | None = None
        self._jobs: dict[str, _MemJob] = {}
        self._pending_cost: dict[tuple[str, int], tuple[str, str, str]] = {}
        self._seq = 0
        self._watch = InMemoryWatchStore()
        self.available = True

    def _require_available(self) -> None:
        if not self.available:
            raise ReflectionStoreError("reflection_store_unavailable")

    def ensure_config(self, config_json: str) -> None:
        with self._lock:
            self._require_available()
            if self._config is None:
                self._config = config_json
            elif self._config != config_json:
                raise ValueError("scheduler_configuration_changed")

    def stage_cost(self, owner: str, work: str, batch: str, seq: int, measurement: str) -> None:
        if len(measurement) > 2048:
            raise ValueError("measurement_too_large")
        with self._lock:
            self._require_available()
            if (batch, seq) in self._pending_cost:
                raise ReflectionStoreError("duplicate_cost_entry")
            self._pending_cost[(batch, seq)] = (owner, work, measurement)

    def cost_batch(self, owner: str, work: str) -> list[tuple[str, int, str]]:
        with self._lock:
            self._require_available()
            matching = [
                (batch, seq, measurement)
                for (batch, seq), (row_owner, row_work, measurement) in self._pending_cost.items()
                if row_owner == owner and row_work == work
            ]
            if not matching:
                return []
            first_batch = min(batch for batch, _, _ in matching)
            batch_rows = [item for item in matching if item[0] == first_batch]
            batch_rows.sort(key=lambda item: item[1])
            return batch_rows[:121]

    def acknowledge_cost(self, owner: str, work: str, batch: str, last_seq: int) -> None:
        with self._lock:
            self._require_available()
            to_remove = [
                key
                for key, (row_owner, row_work, _) in self._pending_cost.items()
                if row_owner == owner and row_work == work and key[0] == batch and key[1] <= last_seq
            ]
            for key in to_remove:
                del self._pending_cost[key]

    def enqueue_job(
        self,
        *,
        owner: str,
        family: str,
        key: str,
        blocks: int,
        prefix: str,
        failed: int,
        target_json: str,
        trigger: Trigger,
        now: int,
        max_jobs: int,
        new_blocks: int,
        prefix_for: Callable[[int], str],
    ) -> str:
        with self._lock:
            self._require_available()
            family_jobs = [job for job in self._jobs.values() if job.owner == owner and job.family == family]
            last = max(family_jobs, key=lambda job: job.blocks) if family_jobs else None
            previous = last.blocks if last is not None else 0
            if last is not None and (blocks < previous or prefix_for(previous) != last.prefix):
                return "history_changed"
            if blocks == previous:
                return "duplicate"
            if trigger == "new_data" and blocks - previous < new_blocks:
                return "below_volume"
            owner_count = sum(1 for job in self._jobs.values() if job.owner == owner)
            if owner_count >= max_jobs:
                return "budget_exhausted"
            self._seq += 1
            self._jobs[key] = _MemJob(
                key=key,
                owner=owner,
                family=family,
                blocks=blocks,
                prefix=prefix,
                failed=failed,
                target_json=target_json,
                trigger=trigger,
                attempts=0,
                due=now,
                state="ready",
                seq=self._seq,
            )
            return "queued"

    def claim_job(
        self,
        *,
        owner: str,
        now: int,
        work_digest: str,
        max_attempts: int,
        lease_seconds: int,
    ) -> tuple[str, Trigger, str, int, int, int, str] | None:
        with self._lock:
            self._require_available()
            for job in self._jobs.values():
                if job.owner == owner and job.state == "leased" and job.due <= now and job.attempts >= max_attempts:
                    job.state = "exhausted"
                    job.target_json = "{}"
            candidates = []
            for job in self._jobs.values():
                if job.owner != owner or job.state not in ("ready", "leased") or job.due > now:
                    continue
                target_data = json.loads(job.target_json) if job.target_json else {}
                if (target_data.get("work_digest") or "") == work_digest:
                    candidates.append(job)
            if not candidates:
                return None
            chosen = min(candidates, key=lambda job: (job.due, job.seq))
            chosen.state = "leased"
            chosen.attempts += 1
            chosen.due = now + lease_seconds
            return (
                chosen.key,
                chosen.trigger,
                chosen.target_json,
                chosen.blocks,
                chosen.attempts,
                chosen.failed,
                chosen.prefix,
            )

    def pending_job(self, *, owner: str, work_digest: str) -> str | None:
        with self._lock:
            self._require_available()
            for job in self._jobs.values():
                if job.owner != owner or job.state not in ("ready", "leased"):
                    continue
                target_data = json.loads(job.target_json) if job.target_json else {}
                if target_data.get("work_digest") == work_digest:
                    return job.state
            return None

    def finish_job(
        self,
        *,
        owner: str,
        key: str,
        attempt: int,
        state: str,
        due: int,
        now: int,
        work_digest: str,
        final_cost: tuple[str, int, str] | None,
    ) -> str:
        with self._lock:
            self._require_available()
            if final_cost is not None:
                batch, seq, measurement = final_cost
                if len(measurement) > 2048:
                    raise ValueError("measurement_too_large")
                self._pending_cost[(batch, seq)] = (owner, work_digest, measurement)
            job = self._jobs.get(key)
            if job is None or job.owner != owner or job.state != "leased" or job.attempts != attempt or job.due <= now:
                return "lease_lost"
            job.state = state
            job.due = due
            if state != "ready":
                job.target_json = "{}"
            return state

    def watch_journal(self) -> WatchJournal:
        return WatchJournal(self._watch)

    def open(self) -> None:
        pass

    def close(self) -> None:
        pass


class PostgresReflectionStore:
    """Multi-replica-safe PostgreSQL reflection queue in its own cognition schema (``V2-D07``, ``V2-D144``)."""

    def __init__(
        self,
        dsn: str,
        *,
        schema_name: str = "cme_cognition",
        queue_name: str = "default",
    ) -> None:
        self.dsn = _validate_postgres_dsn(dsn)
        self.schema_name, self.queue_name = _validate_cognition_identifiers(schema_name, queue_name)
        self._pool: ConnectionPool[Any] | None = None
        self._init_schema()

    def open(self) -> None:
        """Open a persistent synchronous connection pool for repeated calls (closed by :meth:`close`)."""
        if self._pool is None:
            pool = ConnectionPool(
                self.dsn,
                min_size=1,
                max_size=4,
                open=False,
                kwargs={"connect_timeout": 5},
                check=ConnectionPool.check_connection,
            )
            try:
                pool.open(wait=True, timeout=10.0)
            except psycopg.Error as error:
                pool.close()
                raise ReflectionStoreError("reflection_store_unavailable") from error
            self._pool = pool

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            self._pool = None

    @contextmanager
    def _transaction(self) -> Iterator[Connection]:
        try:
            if self._pool is not None:
                with self._pool.connection(timeout=10.0) as conn, conn.transaction():
                    yield conn
                return
            with psycopg.connect(self.dsn, connect_timeout=5) as conn, conn.transaction():
                yield conn
        except psycopg.Error:
            raise ReflectionStoreError("reflection_store_unavailable") from None

    def _table(self, name: str) -> sql.Identifier:
        return sql.Identifier(self.schema_name, name)

    def _init_schema(self) -> None:
        with self._transaction() as conn:
            conn.execute(
                "SELECT pg_catalog.pg_advisory_xact_lock("
                "pg_catalog.hashtext('cme_cognition_ddl'), pg_catalog.hashtext(%s))",
                (self.schema_name,),
            )
            # V2-D07 structural guard: cognition scheduling metadata must never co-locate inside an engine schema.
            engine_present = conn.execute(
                "SELECT 1 FROM pg_catalog.pg_tables WHERE schemaname = %s AND tablename = 'memory_version'",
                (self.schema_name,),
            ).fetchone()
            if engine_present is not None:
                raise ValueError("cognition_schema_must_be_isolated_from_engine")

            # Check existing schema/tables before issuing DDL so least-privilege cognition roles (lacking CREATE on
            # database/schema) can use pre-provisioned cognition tables without requiring DDL privileges.
            required_tables = ("reflection_config", "reflection_jobs", "reflection_pending_cost")
            present = {
                str(row[0])
                for row in conn.execute(
                    "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = %s AND tablename = ANY(%s)",
                    (self.schema_name, list(required_tables)),
                ).fetchall()
            }
            if present == set(required_tables):
                return

            schema_exists = conn.execute(
                "SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = %s",
                (self.schema_name,),
            ).fetchone()
            if schema_exists is None:
                conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema_name)))
            conn.execute(
                sql.SQL(
                    "CREATE TABLE IF NOT EXISTS {t} (  queue_name text PRIMARY KEY,  limits     text NOT NULL)"
                ).format(t=self._table("reflection_config"))
            )
            conn.execute(
                sql.SQL(
                    "CREATE TABLE IF NOT EXISTS {t} ("
                    "  queue_name text NOT NULL,"
                    "  key        text NOT NULL,"
                    "  owner      text NOT NULL,"
                    "  family     text NOT NULL,"
                    "  blocks     integer NOT NULL,"
                    "  prefix     text NOT NULL,"
                    "  failed     integer NOT NULL,"
                    "  target     jsonb NOT NULL,"
                    "  trigger    text NOT NULL,"
                    "  attempts   integer NOT NULL,"
                    "  due        bigint NOT NULL,"
                    "  state      text NOT NULL,"
                    "  seq        bigserial NOT NULL,"
                    "  PRIMARY KEY (queue_name, key),"
                    "  UNIQUE (queue_name, owner, family, blocks)"
                    ")"
                ).format(t=self._table("reflection_jobs"))
            )
            conn.execute(
                sql.SQL(
                    "CREATE INDEX IF NOT EXISTS reflection_jobs_ready_idx ON {t} (queue_name, owner, state, due, seq)"
                ).format(t=self._table("reflection_jobs"))
            )
            conn.execute(
                sql.SQL(
                    "CREATE TABLE IF NOT EXISTS {t} ("
                    "  queue_name  text NOT NULL,"
                    "  owner       text NOT NULL,"
                    "  work        text NOT NULL,"
                    "  batch       text NOT NULL,"
                    "  seq         integer NOT NULL,"
                    "  measurement text NOT NULL CHECK (char_length(measurement) <= 2048),"
                    "  PRIMARY KEY (queue_name, batch, seq)"
                    ")"
                ).format(t=self._table("reflection_pending_cost"))
            )
            conn.execute(
                sql.SQL(
                    "CREATE INDEX IF NOT EXISTS reflection_cost_by_work_idx "
                    "ON {t} (queue_name, owner, work, batch, seq)"
                ).format(t=self._table("reflection_pending_cost"))
            )

    def ensure_config(self, config_json: str) -> None:
        table = self._table("reflection_config")
        with self._transaction() as conn:
            conn.execute(
                sql.SQL(
                    "INSERT INTO {t} (queue_name, limits) VALUES (%s, %s) ON CONFLICT (queue_name) DO NOTHING"
                ).format(t=table),
                (self.queue_name, config_json),
            )
            row = conn.execute(
                sql.SQL("SELECT limits FROM {t} WHERE queue_name = %s").format(t=table),
                (self.queue_name,),
            ).fetchone()
            if row is None or str(row[0]) != config_json:
                raise ValueError("scheduler_configuration_changed")

    def stage_cost(self, owner: str, work: str, batch: str, seq: int, measurement: str) -> None:
        table = self._table("reflection_pending_cost")
        with self._transaction() as conn:
            conn.execute(
                sql.SQL(
                    "INSERT INTO {t} (queue_name, owner, work, batch, seq, measurement) "
                    "VALUES (%s, %s, %s, %s, %s, %s)"
                ).format(t=table),
                (self.queue_name, owner, work, batch, seq, measurement),
            )

    def cost_batch(self, owner: str, work: str) -> list[tuple[str, int, str]]:
        table = self._table("reflection_pending_cost")
        with self._transaction() as conn:
            rows = conn.execute(
                sql.SQL(
                    "SELECT batch, seq, measurement FROM {t} "
                    "WHERE queue_name = %s AND owner = %s AND work = %s "
                    "AND batch = (SELECT min(batch) FROM {t} WHERE queue_name = %s AND owner = %s AND work = %s) "
                    "ORDER BY seq LIMIT 121"
                ).format(t=table),
                (self.queue_name, owner, work, self.queue_name, owner, work),
            ).fetchall()
            return [(str(batch), int(seq), str(measurement)) for batch, seq, measurement in rows]

    def acknowledge_cost(self, owner: str, work: str, batch: str, last_seq: int) -> None:
        table = self._table("reflection_pending_cost")
        with self._transaction() as conn:
            conn.execute(
                sql.SQL(
                    "DELETE FROM {t} WHERE queue_name = %s AND owner = %s AND work = %s AND batch = %s AND seq <= %s"
                ).format(t=table),
                (self.queue_name, owner, work, batch, last_seq),
            )

    def enqueue_job(
        self,
        *,
        owner: str,
        family: str,
        key: str,
        blocks: int,
        prefix: str,
        failed: int,
        target_json: str,
        trigger: Trigger,
        now: int,
        max_jobs: int,
        new_blocks: int,
        prefix_for: Callable[[int], str],
    ) -> str:
        table = self._table("reflection_jobs")
        with self._transaction() as conn:
            # Serialize per-(queue, owner) enqueue checks across replicas so job budget and append-only history hold.
            conn.execute(
                "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext(%s), pg_catalog.hashtext(%s))",
                (f"cme_ref:{self.schema_name}:{self.queue_name}", owner),
            )
            last = conn.execute(
                sql.SQL(
                    "SELECT blocks, prefix FROM {t} WHERE queue_name = %s AND owner = %s AND family = %s "
                    "ORDER BY blocks DESC LIMIT 1"
                ).format(t=table),
                (self.queue_name, owner, family),
            ).fetchone()
            previous = int(last[0]) if last is not None else 0
            if last is not None and (blocks < previous or prefix_for(previous) != str(last[1])):
                return "history_changed"
            if blocks == previous:
                return "duplicate"
            if trigger == "new_data" and blocks - previous < new_blocks:
                return "below_volume"
            count_row = conn.execute(
                sql.SQL("SELECT count(*) FROM {t} WHERE queue_name = %s AND owner = %s").format(t=table),
                (self.queue_name, owner),
            ).fetchone()
            if (int(count_row[0]) if count_row is not None else 0) >= max_jobs:
                return "budget_exhausted"
            conn.execute(
                sql.SQL(
                    "INSERT INTO {t} ("
                    "  queue_name, key, owner, family, blocks, prefix, failed, target, trigger, attempts, due, state"
                    ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, 0, %s, 'ready')"
                ).format(t=table),
                (self.queue_name, key, owner, family, blocks, prefix, failed, target_json, trigger, now),
            )
            return "queued"

    def claim_job(
        self,
        *,
        owner: str,
        now: int,
        work_digest: str,
        max_attempts: int,
        lease_seconds: int,
    ) -> tuple[str, Trigger, str, int, int, int, str] | None:
        table = self._table("reflection_jobs")
        with self._transaction() as conn:
            conn.execute(
                sql.SQL(
                    "UPDATE {t} SET state = 'exhausted', target = '{{}}'::jsonb "
                    "WHERE queue_name = %s AND owner = %s AND state = 'leased' AND due <= %s AND attempts >= %s"
                ).format(t=table),
                (self.queue_name, owner, now, max_attempts),
            )
            row = conn.execute(
                sql.SQL(
                    "SELECT key, trigger, target::text, blocks, attempts, failed, prefix FROM {t} "
                    "WHERE queue_name = %s AND owner = %s AND state IN ('ready', 'leased') AND due <= %s "
                    "AND COALESCE(target->>'work_digest', '') = %s "
                    "ORDER BY due, seq FOR UPDATE SKIP LOCKED LIMIT 1"
                ).format(t=table),
                (self.queue_name, owner, now, work_digest),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                sql.SQL(
                    "UPDATE {t} SET state = 'leased', attempts = attempts + 1, due = %s "
                    "WHERE queue_name = %s AND key = %s"
                ).format(t=table),
                (now + lease_seconds, self.queue_name, row[0]),
            )
            return (
                str(row[0]),
                row[1],  # type: ignore[return-value]
                str(row[2]),
                int(row[3]),
                int(row[4]) + 1,
                int(row[5]),
                str(row[6]),
            )

    def pending_job(self, *, owner: str, work_digest: str) -> str | None:
        table = self._table("reflection_jobs")
        with self._transaction() as conn:
            row = conn.execute(
                sql.SQL(
                    "SELECT state FROM {t} WHERE queue_name = %s AND owner = %s "
                    "AND state IN ('ready', 'leased') AND target->>'work_digest' = %s LIMIT 1"
                ).format(t=table),
                (self.queue_name, owner, work_digest),
            ).fetchone()
            return str(row[0]) if row is not None else None

    def finish_job(
        self,
        *,
        owner: str,
        key: str,
        attempt: int,
        state: str,
        due: int,
        now: int,
        work_digest: str,
        final_cost: tuple[str, int, str] | None,
    ) -> str:
        jobs_table = self._table("reflection_jobs")
        cost_table = self._table("reflection_pending_cost")
        with self._transaction() as conn:
            if final_cost is not None:
                batch, seq, measurement = final_cost
                conn.execute(
                    sql.SQL(
                        "INSERT INTO {t} (queue_name, owner, work, batch, seq, measurement) "
                        "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (queue_name, batch, seq) DO NOTHING"
                    ).format(t=cost_table),
                    (self.queue_name, owner, work_digest, batch, seq, measurement),
                )
            cursor = conn.execute(
                sql.SQL(
                    "UPDATE {t} SET state = %s, due = %s, "
                    "target = CASE WHEN %s = 'ready' THEN target ELSE '{{}}'::jsonb END "
                    "WHERE queue_name = %s AND key = %s AND owner = %s AND state = 'leased' "
                    "AND attempts = %s AND due > %s"
                ).format(t=jobs_table),
                (state, due, state, self.queue_name, key, owner, attempt, now),
            )
            return state if cursor.rowcount else "lease_lost"

    def watch_journal(self) -> WatchJournal:
        return WatchJournal(
            PostgresWatchStore(
                self.dsn,
                schema_name=self.schema_name,
                queue_name=self.queue_name,
                pool=self._pool,
            )
        )


class ReflectionQueue:
    """Multi-replica-safe leases and lifetime budgets shared by Tier-B reflection workers (``V2-D07``, ``V2-D144``)."""

    def __init__(
        self,
        store: str | ReflectionStore,
        limits: ReflectionLimits,
        *,
        schema_name: str = "cme_cognition",
        queue_name: str = "default",
    ) -> None:
        self.limits = limits
        self.schema_name = schema_name
        self.queue_name = queue_name
        if isinstance(store, str):
            self._store: ReflectionStore = PostgresReflectionStore(
                store, schema_name=schema_name, queue_name=queue_name
            )
        elif isinstance(store, ReflectionStore):
            self._store = store
        else:
            raise ValueError("postgres_dsn_required")
        self._store.ensure_config(json.dumps(asdict(limits), sort_keys=True))

    def __enter__(self) -> Self:
        self._store.open()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._store.close()

    def watch_journal(self) -> WatchJournal:
        """Return a :class:`WatchJournal` sharing this queue's backing store and namespace."""
        return self._store.watch_journal()

    def stage_cost(self, ctx: CallerContext, look: ReflectionLook, batch: str, seq: int, measurement: str) -> None:
        self._store.stage_cost(_owner(ctx), look.target.work_digest, batch, seq, measurement)

    def cost_batch(self, ctx: CallerContext, work: str) -> list[tuple[str, int, str]]:
        return self._store.cost_batch(_owner(ctx), work)

    def acknowledge_cost(self, ctx: CallerContext, work: str, batch: str, last_seq: int) -> None:
        self._store.acknowledge_cost(_owner(ctx), work, batch, last_seq)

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
        return self._store.enqueue_job(
            owner=owner,
            family=family,
            key=key,
            blocks=n,
            prefix=block_history(fingerprints),
            failed=sum(b.failed for b in blocks),
            target_json=json.dumps(asdict(target)),
            trigger=trigger,
            now=now,
            max_jobs=self.limits.jobs,
            new_blocks=self.limits.new_blocks,
            prefix_for=lambda count: block_history(fingerprints[:count]),
        )

    def claim(self, ctx: CallerContext, *, now: int, work_digest: str | None = None) -> ReflectionLook | None:
        owner = _owner(ctx)
        row = self._store.claim_job(
            owner=owner,
            now=now,
            work_digest=work_digest or "",
            max_attempts=self.limits.attempts,
            lease_seconds=self.limits.lease_seconds,
        )
        if row is None:
            return None
        key, trigger, target_json, blocks, attempt, failed, prefix = row
        return ReflectionLook(
            key,
            trigger,
            ReflectionTarget(**json.loads(target_json)),
            blocks,
            attempt,
            failed,
            self.limits.jobs,
            prefix,
        )

    def pending(self, ctx: CallerContext, work_digest: str) -> str | None:
        """Report a matching reservation which is waiting for backoff or lease expiry."""
        return self._store.pending_job(owner=_owner(ctx), work_digest=work_digest)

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
        return self._store.finish_job(
            owner=owner,
            key=look.idempotency_key,
            attempt=look.attempt,
            state=state,
            due=due,
            now=now,
            work_digest=look.target.work_digest,
            final_cost=final_cost,
        )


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
    except ReflectionStoreError:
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
    except ReflectionStoreError:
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
    except ReflectionStoreError:
        return "queue_failure"

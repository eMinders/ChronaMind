"""Consume a budgeted stream of link receipts supplied by the reflection scheduler.

Notification receipts live in a PostgreSQL cognition-local schema (or an in-memory store for unit tests), never in
local SQLite files and never inside the memory engine's schema (``V2-D07``, ``V2-D144``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import islice
from typing import Any, Literal, Protocol, cast, runtime_checkable

import psycopg
from psycopg import Connection, sql
from psycopg.conninfo import conninfo_to_dict
from psycopg_pool import ConnectionPool

from chronamind_cognition.candidates import Context, PublicAPI

_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


class _Association(Protocol):
    association_id: str
    evidence_type: str | None
    target_id: str
    evidence_id: str
    eligible: bool
    lifecycle: str
    stale: bool


type Action = Literal["confirm", "reverify", "refute", "refuse"]


@dataclass(frozen=True, slots=True)
class Notification:
    action: Action
    artifact_id: str
    evidence_id: str
    notification_key: str


def _digest(*values: str) -> str:
    return hashlib.sha256(json.dumps(values, ensure_ascii=True).encode()).hexdigest()


def _validate_postgres_dsn(dsn: str) -> str:
    if not isinstance(dsn, str) or not dsn.strip() or dsn.strip().lower().startswith("sqlite"):
        raise ValueError("postgres_dsn_required")
    try:
        params = conninfo_to_dict(dsn)
    except psycopg.ProgrammingError:
        raise ValueError("postgres_dsn_required") from None
    if not params.get("dbname") or not params.get("user"):
        raise ValueError("postgres_dsn_required")
    return dsn


def _validate_cognition_identifiers(schema_name: str, queue_name: str) -> tuple[str, str]:
    if not isinstance(schema_name, str) or not _SCHEMA_RE.fullmatch(schema_name):
        raise ValueError("invalid_cognition_schema")
    if not isinstance(queue_name, str) or not 1 <= len(queue_name.strip()) <= 128:
        raise ValueError("invalid_queue_name")
    return schema_name, queue_name.strip()


@runtime_checkable
class WatchStore(Protocol):
    """Backing store for cognition-local contradiction notification receipts."""

    def seen(self, key: str) -> bool: ...

    def record(self, key: str, action: str, evidence_digest: str, target_digest: str) -> bool: ...


class InMemoryWatchStore:
    """Thread-safe in-memory notification store for deterministic unit tests without PostgreSQL."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[str, tuple[str, str, str]] = {}

    def seen(self, key: str) -> bool:
        with self._lock:
            return key in self._rows

    def record(self, key: str, action: str, evidence_digest: str, target_digest: str) -> bool:
        with self._lock:
            if key in self._rows:
                return False
            self._rows[key] = (action, evidence_digest, target_digest)
            return True


class PostgresWatchStore:
    """Multi-replica-safe PostgreSQL notification journal isolated from the engine schema (``V2-D07``)."""

    def __init__(
        self,
        dsn: str,
        *,
        schema_name: str = "cme_cognition",
        queue_name: str = "default",
        pool: ConnectionPool[Any] | None = None,
    ) -> None:
        self.dsn = _validate_postgres_dsn(dsn)
        self.schema_name, self.queue_name = _validate_cognition_identifiers(schema_name, queue_name)
        self._pool = pool
        self._init_schema()

    @contextmanager
    def _transaction(self) -> Iterator[Connection]:
        if self._pool is not None:
            with self._pool.connection(timeout=10.0) as conn, conn.transaction():
                yield conn
            return
        with psycopg.connect(self.dsn, connect_timeout=5) as conn, conn.transaction():
            yield conn

    def _init_schema(self) -> None:
        with self._transaction() as conn:
            conn.execute(
                "SELECT pg_catalog.pg_advisory_xact_lock("
                "pg_catalog.hashtext('cme_cognition_ddl'), pg_catalog.hashtext(%s))",
                (self.schema_name,),
            )
            exists = conn.execute(
                "SELECT 1 FROM pg_catalog.pg_tables WHERE schemaname = %s AND tablename = 'memory_version'",
                (self.schema_name,),
            ).fetchone()
            if exists is not None:
                raise ValueError("cognition_schema_must_be_isolated_from_engine")
            table_exists = conn.execute(
                "SELECT 1 FROM pg_catalog.pg_tables "
                "WHERE schemaname = %s AND tablename = 'reflection_watch_notifications'",
                (self.schema_name,),
            ).fetchone()
            if table_exists is not None:
                return
            schema_exists = conn.execute(
                "SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = %s",
                (self.schema_name,),
            ).fetchone()
            if schema_exists is None:
                conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema_name)))
            conn.execute(
                sql.SQL(
                    "CREATE TABLE IF NOT EXISTS {t} ("
                    "  queue_name text NOT NULL,"
                    "  key        text NOT NULL,"
                    "  action     text NOT NULL,"
                    "  evidence   text NOT NULL,"
                    "  target     text NOT NULL,"
                    "  PRIMARY KEY (queue_name, key)"
                    ")"
                ).format(t=sql.Identifier(self.schema_name, "reflection_watch_notifications"))
            )

    def seen(self, key: str) -> bool:
        table = sql.Identifier(self.schema_name, "reflection_watch_notifications")
        with self._transaction() as conn:
            row = conn.execute(
                sql.SQL("SELECT 1 FROM {t} WHERE queue_name = %s AND key = %s").format(t=table),
                (self.queue_name, key),
            ).fetchone()
            return row is not None

    def record(self, key: str, action: str, evidence_digest: str, target_digest: str) -> bool:
        table = sql.Identifier(self.schema_name, "reflection_watch_notifications")
        with self._transaction() as conn:
            cursor = conn.execute(
                sql.SQL(
                    "INSERT INTO {t} (queue_name, key, action, evidence, target) "
                    "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (queue_name, key) DO NOTHING"
                ).format(t=table),
                (self.queue_name, key, action, evidence_digest, target_digest),
            )
            return cursor.rowcount == 1


class WatchJournal:
    """Cognition-local notification receipts, shared by scheduler retries and replicas. IDs are digested."""

    def __init__(
        self,
        store: str | WatchStore,
        *,
        schema_name: str = "cme_cognition",
        queue_name: str = "default",
    ) -> None:
        if isinstance(store, str):
            self._store: WatchStore = PostgresWatchStore(store, schema_name=schema_name, queue_name=queue_name)
        elif isinstance(store, WatchStore):
            self._store = store
        else:
            raise ValueError("postgres_dsn_required")

    def seen(self, key: str) -> bool:
        return self._store.seen(key)

    def record(self, notice: Notification) -> bool:
        return self._store.record(
            notice.notification_key,
            notice.action,
            _digest(notice.evidence_id),
            _digest(notice.artifact_id),
        )


async def watch_contradictions[C: Context](
    engine: PublicAPI[C], ctx: C, association_ids: Iterable[str], *, journal: WatchJournal, budget: int = 16
) -> tuple[Notification, ...]:
    """Consume at most ``budget`` receipts in scheduler order, including duplicates and refused edges.

    Return confirmation and re-verification work to the scheduler. Only a fresh owned inference can be retired.
    The engine rechecks the edge in its write transaction. Each committed retirement has a database audit event.
    """
    if ctx.tier != "B" or not ctx.write_scope.startswith(f"/u/{ctx.principal}/"):
        raise PermissionError("tier_b_own_scope_required")
    if type(budget) is not int or not 0 <= budget <= 32 or isinstance(association_ids, (str, bytes)):
        raise ValueError("watcher_budget_invalid")
    if not budget:
        return ()
    notices: list[Notification] = []
    for edge_id in islice(association_ids, budget):
        if not isinstance(edge_id, str) or not edge_id.strip() or len(edge_id) > 256 or "\x00" in edge_id:
            raise ValueError("association_id_invalid")
        try:
            edge = cast(_Association, await engine.call(ctx, "stats", {"artifact_id": edge_id}))
            if getattr(edge, "association_id", None) != edge_id:
                continue
            action: Action
            if edge.lifecycle == "retired":
                continue
            if not edge.eligible:
                action = "refuse"
            elif edge.lifecycle in ("observed", "asserted"):
                action = "confirm"
            elif edge.lifecycle == "inferred":
                action = "reverify" if edge.stale else "refute"
            else:
                action = "refuse"
            key = _digest(ctx.principal, ctx.write_scope, edge_id, action)
            if await asyncio.to_thread(journal.seen, key):
                continue
            if action == "refute":
                receipt = await engine.call(
                    ctx,
                    "refute",
                    {
                        "artifact_id": edge.target_id,
                        "reason": "contradiction_watcher",
                        "counter_evidence": [
                            {"type": edge.evidence_type, "ref": edge.evidence_id, "association_id": edge_id}
                        ],
                    },
                )
                if getattr(receipt, "effect", None) != "retired" or getattr(receipt, "id", None) != edge.target_id:
                    continue
        except Exception as error:
            if getattr(error, "code", None) == "forbidden" or (
                getattr(error, "code", None) == "precondition_failed"
                and getattr(error, "detail", None)
                in {"contradiction_changed", "artifact_not_inferable", "already_retired"}
            ):
                continue
            raise
        notice = Notification(action, edge.target_id, edge.evidence_id, key)
        if await asyncio.to_thread(journal.record, notice):
            notices.append(notice)
    return tuple(notices)

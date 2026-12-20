"""Claim, ask, write: pooled, auto-reconnecting concurrent slow-lane worker under the tenant's own role."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from math import isfinite, ldexp

import structlog
from psycopg import AsyncConnection, InterfaceError, OperationalError, sql
from psycopg.rows import tuple_row
from psycopg_pool import AsyncConnectionPool, PoolClosed, PoolTimeout

from custom_memory_engine.clock import ClockTick
from custom_memory_engine.deletion.closure import current_deletion_epoch, require_current_deletion_epoch
from custom_memory_engine.deletion.markers import RestoreNotReconciled, TurnErased, turn_is_erased
from custom_memory_engine.engine.cost_accounting import CostLedger
from custom_memory_engine.engine.index_maintenance import JOB_KIND, logical_index, perform_inline, reindex_concurrently
from custom_memory_engine.engine.ingest import TurnInput
from custom_memory_engine.queue.contracts import Job
from custom_memory_engine.security.scoping import tenant_scope
from custom_memory_engine.semantic import judgements
from custom_memory_engine.semantic.contextual import load_current_preference_offers
from custom_memory_engine.semantic.contracts import (
    MAX_COOLDOWN_SECONDS,
    RETRYABLE_STATUS,
    Embedder,
    ExtractionRequest,
    ExtractionResult,
    RelationAdjudicator,
    RetryableModelFailure,
    StructuredExtractor,
)
from custom_memory_engine.semantic.entities import EntityAdjudicator
from custom_memory_engine.semantic.ingestor import apply_extraction
from custom_memory_engine.semantic.slow_lane import JobFailure, claim_one, complete_one, recover_stale, renew_lease
from custom_memory_engine.worker.probe import WorkerMetrics
from custom_memory_engine.worker.reembedding import JOB_KIND as EMBEDDING_BACKFILL_KIND
from custom_memory_engine.worker.reembedding import backfill
from custom_memory_engine.worker.spend import SpendPolicy, measure

logger = structlog.get_logger(__name__)

#: The job kinds this worker serves. ``index_rebuild`` is enqueued by ``rebuild_index``; a worker claiming
#: only extraction would leave every maintenance job queued for ever.
KINDS = ("semantic_extraction", JOB_KIND, EMBEDDING_BACKFILL_KIND)

type ConnectionSource = AsyncConnection | AsyncConnectionPool


@dataclass(frozen=True)
class WorkerSettings:
    """What the loop needs. Model adapters are injected, so the loop never names a provider or a model."""

    role: str
    users: tuple[str, ...]
    extractor: StructuredExtractor
    schema: str = "cme_engine"
    embedder: Embedder | None = None
    adjudicator: RelationAdjudicator | None = None
    entity_adjudicator: EntityAdjudicator | None = None
    #: Seconds between polls when nothing is due. Also the recovery cadence: an idle cycle returns expired leases.
    idle_poll: float = 5.0
    include_current_self_preferences: bool = False
    contextual_preference_extraction: bool = False
    #: Maximum concurrent tenant jobs executed in parallel when running against a connection pool (``V2-D144``).
    concurrency: int = 2
    pool_min: int = 1
    #: Defaults to ``max(pool_min, concurrency + 1)`` so ``/healthz`` and ``/metrics`` always keep reserved capacity.
    pool_max: int | None = None
    reconnect_initial_delay: float = 0.5
    reconnect_max_delay: float = 30.0
    http_host: str = "127.0.0.1"
    #: HTTP port for worker ``/healthz`` and ``/metrics``; ``0`` disables the HTTP probe server in ``run_worker.py``.
    http_port: int = 8101
    spend: SpendPolicy = SpendPolicy()

    def __post_init__(self) -> None:
        if (
            isinstance(self.idle_poll, bool)
            or not isinstance(self.idle_poll, int | float)
            or not isfinite(self.idle_poll)
            or self.idle_poll <= 0.0
        ):
            raise ValueError("cme_worker_idle_poll_invalid")
        if isinstance(self.concurrency, bool) or not isinstance(self.concurrency, int) or self.concurrency < 1:
            raise ValueError("cme_worker_concurrency_invalid")
        if isinstance(self.pool_min, bool) or not isinstance(self.pool_min, int) or self.pool_min < 1:
            raise ValueError("cme_worker_pool_min_invalid")
        if self.pool_max is not None:
            if (
                isinstance(self.pool_max, bool)
                or not isinstance(self.pool_max, int)
                or self.pool_max < max(self.pool_min, self.concurrency + 1)
            ):
                raise ValueError("cme_worker_pool_max_invalid")
        if (
            isinstance(self.reconnect_initial_delay, bool)
            or not isinstance(self.reconnect_initial_delay, int | float)
            or not isfinite(self.reconnect_initial_delay)
            or self.reconnect_initial_delay <= 0.0
        ):
            raise ValueError("cme_worker_reconnect_initial_seconds_invalid")
        if (
            isinstance(self.reconnect_max_delay, bool)
            or not isinstance(self.reconnect_max_delay, int | float)
            or not isfinite(self.reconnect_max_delay)
            or self.reconnect_max_delay < self.reconnect_initial_delay
        ):
            raise ValueError("cme_worker_reconnect_max_seconds_invalid")
        if (
            isinstance(self.http_port, bool)
            or not isinstance(self.http_port, int)
            or not (0 <= self.http_port <= 65535)
        ):
            raise ValueError("cme_worker_port_invalid")

    @property
    def effective_pool_max(self) -> int:
        return self.pool_max if self.pool_max is not None else max(self.pool_min, self.concurrency + 1)


def open_worker_pool(dsn: str, settings: WorkerSettings) -> AsyncConnectionPool:
    """Create an unopened :class:`AsyncConnectionPool` configured with identity-free session defaults (``T-14``)."""

    async def configure(connection: AsyncConnection) -> None:
        await connection.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(settings.schema)))
        await connection.execute("SET timezone = 'UTC'")

    return AsyncConnectionPool(
        dsn,
        min_size=settings.pool_min,
        max_size=settings.effective_pool_max,
        open=False,
        kwargs={"autocommit": True, "connect_timeout": 5},
        check=AsyncConnectionPool.check_connection,
        configure=configure,
    )


def _is_db_connection_error(error: BaseException) -> bool:
    return isinstance(error, OperationalError | InterfaceError | PoolTimeout | PoolClosed)


@asynccontextmanager
async def _borrow(source: ConnectionSource, *, acquire_timeout: float = 10.0) -> AsyncIterator[AsyncConnection]:
    if isinstance(source, AsyncConnectionPool):
        async with source.connection(timeout=acquire_timeout) as connection:
            yield connection
        return
    yield source


class _Rollback(Exception):  # noqa: N818 - a control-flow signal, not an error
    """Raised to end a dry run's transaction with a rollback."""


async def load_turn(connection: AsyncConnection, settings: WorkerSettings, user_id: str, turn_id: str) -> TurnInput:
    """The verbatim turn a job refers to, read under the tenant's own role and row-level security."""
    turn, _ = await _load_turn(connection, settings, user_id, turn_id)
    return turn


async def _load_turn(
    connection: AsyncConnection, settings: WorkerSettings, user_id: str, turn_id: str
) -> tuple[TurnInput, int]:
    """The turn and the deletion epoch it was read at, in one snapshot: the epoch the write must still be at (F5).

    A turn a deletion marked (``erased_turn``, ``T-46``) raises :class:`TurnErased` before any model sees it. The flag
    is read *after* the epoch: a deletion that commits in between either is visible here, or advanced the epoch the
    write is checked against, so no interleaving lets a marked turn be extracted and written.
    """
    async with tenant_scope(connection, user_id, role=settings.role):
        epoch = await current_deletion_epoch(connection, user_id, schema_name=settings.schema)
        if await turn_is_erased(connection, user_id=user_id, turn_id=turn_id, schema_name=settings.schema):
            raise TurnErased
        async with connection.cursor(row_factory=tuple_row) as cursor:
            await cursor.execute(
                sql.SQL(
                    "SELECT id, user_id, session_id, sequence_no, role, content, occurred_at "
                    "FROM {t} WHERE id = %s AND user_id = %s"
                ).format(t=sql.Identifier(settings.schema, "turn")),
                (turn_id, user_id),
            )
            row = await cursor.fetchone()
    if row is None:
        raise LookupError("turn_missing")  # failed, backed off, eventually dead-lettered: visible, not silent
    return _turn(row), epoch


def _turn(row: tuple[object, ...]) -> TurnInput:
    return TurnInput(
        turn_id=str(row[0]),
        user_id=str(row[1]),
        session_id=str(row[2]),
        sequence_no=int(row[3]),  # type: ignore[arg-type]
        role="assistant" if str(row[4]) == "assistant" else "user",  # the column is constrained to these two
        content=str(row[5]),
        occurred_at=row[6],  # type: ignore[arg-type]
    )


async def run_once(
    source: ConnectionSource,
    user_id: str,
    settings: WorkerSettings,
    *,
    metrics: WorkerMetrics | None = None,
) -> str:
    """One claim and the work it names. Returns ``idle`` or ``<status>:<job id>``, for the log and for a test.

    Nothing is *run* in a restored database the erasure journal has not been replayed into (``T-46``): the
    backup still holds the turns and jobs of deletions made after it, and extracting them would re-derive what was
    deleted. A claimed job is put back without spending an attempt, and this answers ``unreconciled`` until
    ``scripts/erasure_journal.py replay`` records this database.
    """
    try:
        async with _borrow(source) as connection:
            job = await claim_one(
                connection,
                user_id,
                schema_name=settings.schema,
                kinds=KINDS,
                role=settings.role,
                require_reconciled=True,
            )
    except RestoreNotReconciled:
        logger.warning("slow_lane_restore_not_reconciled", user_id=user_id)
        if metrics is not None:
            metrics.record_job(kind="semantic_extraction", outcome="unreconciled", duration_seconds=0.0)
        return "unreconciled"
    if job is None:
        return "idle"

    started = time.perf_counter()
    if metrics is not None:
        metrics.inc_inflight()
    try:
        if job.kind == JOB_KIND:
            outcome = await _rebuild(source, user_id, job, settings)
        elif job.kind == EMBEDDING_BACKFILL_KIND:
            outcome = await _reembed(source, user_id, job, settings)
        else:
            outcome = await _extract(source, user_id, job, settings)
        if metrics is not None:
            status = outcome.split(":", 1)[0]
            metrics.record_job(kind=job.kind, outcome=status, duration_seconds=time.perf_counter() - started)
        return outcome
    except BaseException:
        if metrics is not None:
            metrics.record_job(kind=job.kind, outcome="error", duration_seconds=time.perf_counter() - started)
        raise
    finally:
        if metrics is not None:
            metrics.dec_inflight()


async def _fail(source: ConnectionSource, user_id: str, job: Job, settings: WorkerSettings, error: Exception) -> str:
    """Record a failure that happened *before* the write, with the same backoff and dead-letter rule as one during it.

    Without this an extraction that raised (a provider outage, a malformed answer) left its job ``running`` until the
    lease expired ten minutes later, and the attempt budget was spent on waiting rather than on retrying.
    """

    async def reraise(conn: AsyncConnection, claimed: Job, tick: ClockTick) -> None:
        del conn, claimed, tick
        raise error

    async with _borrow(source) as connection:
        result = await complete_one(connection, user_id, job, reraise, schema_name=settings.schema, role=settings.role)
    return f"{result.status}:{job.id}"


def _model_failure(code: int | str) -> JobFailure:
    """Only known diagnostic codes can reach queue logs, even for an injected extractor."""
    if isinstance(code, str) and (match := re.fullmatch(r"model_http_([45][0-9]{2})", code)):
        return JobFailure(code, terminal=int(match[1]) not in RETRYABLE_STATUS)
    if code == "model_identity_unverified":
        return JobFailure("model_identity_unverified", terminal=True)
    if code in (
        "model_output_not_json",
        "model_output_not_an_object",
        "model_output_missing_claims",
        "model_output_truncated",
    ):
        return JobFailure(str(code))
    return JobFailure("extraction_model_error")


async def _episode_scope(connection: AsyncConnection, turn: TurnInput, schema: str) -> str:
    """Extraction jobs name a turn. Its fast-lane episode identifies the scope where claims belong."""
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL(
                "SELECT DISTINCT m.scope_path FROM {mv} m JOIN {ev} e "
                "ON e.user_id=m.user_id AND e.version_id=m.id WHERE m.user_id=%s AND e.turn_id=%s "
                "AND m.kind='episode' AND e.source_type='turn' LIMIT 2"
            ).format(mv=sql.Identifier(schema, "memory_version"), ev=sql.Identifier(schema, "memory_evidence")),
            (turn.user_id, turn.turn_id),
        )
        scopes = await cursor.fetchall()
    if len(scopes) > 1:
        raise JobFailure("ambiguous_episode_scope", terminal=True)
    return str(scopes[0][0]) if scopes else f"/u/{turn.user_id}/"


#: Number of preceding session turns loaded as read-only context for pronoun/coreference resolution.
CONTEXT_TURN_LIMIT = 6


async def _recent_turn_context(
    connection: AsyncConnection, turn: TurnInput, schema: str, *, limit: int = CONTEXT_TURN_LIMIT
) -> tuple[str, ...]:
    """Load recent preceding non-erased turns in the same session for pronoun and coreference resolution."""
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL(
                "SELECT t.role, t.content FROM {t} t "
                "WHERE t.user_id = %s AND t.session_id = %s AND t.sequence_no < %s "
                "AND NOT EXISTS ("
                "  SELECT 1 FROM {et} et WHERE et.user_id = t.user_id AND et.turn_id = t.id"
                ") "
                "ORDER BY t.sequence_no DESC LIMIT %s"
            ).format(
                t=sql.Identifier(schema, "turn"),
                et=sql.Identifier(schema, "erased_turn"),
            ),
            (turn.user_id, turn.session_id, turn.sequence_no, limit),
        )
        rows = await cursor.fetchall()
    return tuple(f"{role}: {content}" for role, content in reversed(rows))


async def _active_users(source: ConnectionSource, settings: WorkerSettings) -> tuple[str, ...]:
    """Return the explicitly configured tenant list served by this worker."""
    del source
    return settings.users


async def _extract(source: ConnectionSource, user_id: str, job: Job, settings: WorkerSettings) -> str:
    """``semantic_extraction``: read the turn, call every model with no transaction open, then write."""
    if job.turn_id is None:
        return await _fail(source, user_id, job, settings, LookupError("job_without_turn"))
    scope = f"/u/{user_id}/"
    try:
        async with _borrow(source) as connection:
            turn, epoch = await _load_turn(connection, settings, user_id, job.turn_id)
            offers = ()
            context: tuple[str, ...] = ()
            async with tenant_scope(connection, user_id, role=settings.role):
                await require_current_deletion_epoch(connection, user_id, epoch, schema_name=settings.schema)
                scope = await _episode_scope(connection, turn, settings.schema)
                context = await _recent_turn_context(connection, turn, settings.schema)
                if settings.contextual_preference_extraction and turn.role == "user":
                    offers = await load_current_preference_offers(
                        connection,
                        user_id=user_id,
                        scope_path=scope,
                        event_at=turn.occurred_at,
                        schema_name=settings.schema,
                    )

        @asynccontextmanager
        async def ledger() -> AsyncIterator[CostLedger]:
            async with _borrow(source) as conn, tenant_scope(conn, user_id, role=settings.role):
                yield CostLedger(conn, schema_name=settings.schema)

        with measure(ledger, settings.spend, user_id, "semantic_extraction"):
            extraction: ExtractionResult = await settings.extractor.extract(
                ExtractionRequest(
                    text=turn.content,
                    occurred_at=turn.occurred_at.isoformat(),
                    scope_path=scope,
                    context=context,
                    preference_offers=offers,
                )
            )

        if "model_error" in extraction.diagnostics:
            raise _model_failure(extraction.diagnostics["model_error"])

        async def dry_run(
            embedder: Embedder | None, relations: RelationAdjudicator | None, entities: EntityAdjudicator | None
        ) -> None:
            try:
                async with _borrow(source) as connection, tenant_scope(connection, user_id, role=settings.role):
                    await apply_extraction(
                        connection,
                        user_id=user_id,
                        scope_path=scope,
                        turn=turn,
                        episode_id=None,
                        extraction=extraction,
                        embedder=embedder,
                        adjudicator=relations,
                        entity_adjudicator=entities,
                        schema_name=settings.schema,
                        include_current_self_preferences=settings.include_current_self_preferences,
                        preference_offers=offers,
                        contextual_preference_extraction=settings.contextual_preference_extraction,
                    )
                    raise _Rollback
            except _Rollback:
                pass

        with measure(ledger, settings.spend, user_id, "semantic_adjudication"):
            sheet = await judgements.prepare(
                extraction,
                dry_run,
                embedder=settings.embedder,
                adjudicator=settings.adjudicator,
                entity_adjudicator=settings.entity_adjudicator,
            )
    except RetryableModelFailure as error:
        failure = JobFailure(
            error.code,
            retry_after_seconds=error.retry_after_seconds,
            terminal=error.retry_after_seconds > MAX_COOLDOWN_SECONDS,
        )
        return await _fail(source, user_id, job, settings, failure)
    except Exception as error:  # noqa: BLE001 - a failed job is data, recorded with backoff; DB drops propagate to reconnect
        if _is_db_connection_error(error):
            raise
        return await _fail(source, user_id, job, settings, error)

    async def write(conn: AsyncConnection, claimed: Job, tick: ClockTick) -> None:
        del claimed
        # F5: everything above was read and judged at `epoch`. A deletion that committed since makes this write a
        # resurrection, so it is refused here, inside the write transaction, and `complete_one` dead-letters the job.
        await require_current_deletion_epoch(conn, user_id, epoch, schema_name=settings.schema)
        await apply_extraction(
            conn,
            user_id=user_id,
            scope_path=scope,
            turn=turn,
            episode_id=None,  # the fast lane already wrote it
            extraction=extraction,
            # replay only: inside this transaction no adapter may call a model
            embedder=sheet.embedder(),
            adjudicator=sheet.replay_relations() if settings.adjudicator is not None else None,
            entity_adjudicator=sheet.replay_entities() if settings.entity_adjudicator is not None else None,
            schema_name=settings.schema,
            clock_tick=tick,
            include_current_self_preferences=settings.include_current_self_preferences,
            preference_offers=offers,
            contextual_preference_extraction=settings.contextual_preference_extraction,
        )

    async with _borrow(source) as connection:
        result = await complete_one(connection, user_id, job, write, schema_name=settings.schema, role=settings.role)
    return f"{result.status}:{job.id}"


async def _rebuild(source: ConnectionSource, user_id: str, job: Job, settings: WorkerSettings) -> str:
    """``rebuild_index``: two shapes that cannot share a transaction boundary.

    ``fts``/``vector`` run ``REINDEX... CONCURRENTLY``, which PostgreSQL refuses inside a transaction block and which
    needs the index *owner*, so it runs on an autocommit connection as the connecting role — maintenance
    is the one thing the restricted role cannot do — and the job is then completed by a writer with nothing to write.
    ``closure_hash`` recomputes a derived column, so it runs inside the job's tenant transaction like other writes.
    """
    payload = job.payload if isinstance(job.payload, dict) else {}
    try:
        index = logical_index(payload.get("index"))
    except Exception as error:  # noqa: BLE001 - a malformed payload is a failed job, not a crashed worker
        return await _fail(source, user_id, job, settings, error)
    if index == "closure_hash":

        async def reseal(conn: AsyncConnection, claimed: Job, tick: ClockTick) -> None:
            del tick
            await perform_inline(conn, claimed, schema_name=settings.schema)

        async with _borrow(source) as connection:
            result = await complete_one(
                connection, user_id, job, reseal, schema_name=settings.schema, role=settings.role
            )
        return f"{result.status}:{job.id}"
    try:
        async with _borrow(source) as connection:
            outcome = await reindex_concurrently(connection, index, schema_name=settings.schema)
    except Exception as error:  # noqa: BLE001
        if _is_db_connection_error(error):
            raise
        return await _fail(source, user_id, job, settings, error)
    logger.info("index_rebuild_completed", index=index, rebuilt=len(outcome.rebuilt), absent=len(outcome.absent))

    async def nothing(conn: AsyncConnection, claimed: Job, tick: ClockTick) -> None:
        del conn, claimed, tick

    async with _borrow(source) as connection:
        result = await complete_one(connection, user_id, job, nothing, schema_name=settings.schema, role=settings.role)
    return f"{result.status}:{job.id}"


async def _reembed(source: ConnectionSource, user_id: str, job: Job, settings: WorkerSettings) -> str:
    """Run the model outside the completion transaction, then write under the tenant role."""
    if (
        settings.embedder is None
        or not isinstance(job.payload, dict)
        or not isinstance(job.payload.get("target_model"), str)
    ):
        return await _fail(source, user_id, job, settings, ValueError("embedding_backfill_configuration_invalid"))
    target_model = job.payload["target_model"]
    assert isinstance(target_model, str)
    try:
        async with _borrow(source) as connection:

            async def keep_lease() -> bool:
                return await renew_lease(connection, user_id, job, schema_name=settings.schema, role=settings.role)

            count = await backfill(
                connection,
                user_id=user_id,
                target_model=target_model,
                embedder=settings.embedder,
                schema_name=settings.schema,
                role=settings.role,
                renew_lease=keep_lease,
            )
    except Exception as error:  # noqa: BLE001 - queue failure handling owns retry policy
        if _is_db_connection_error(error):
            raise
        return await _fail(source, user_id, job, settings, error)

    async def nothing(conn: AsyncConnection, claimed: Job, tick: ClockTick) -> None:
        del conn, claimed, tick

    async with _borrow(source) as connection:
        result = await complete_one(connection, user_id, job, nothing, schema_name=settings.schema, role=settings.role)
    logger.info("embedding_backfill_completed", user_id=user_id, rows=count)
    return f"{result.status}:{job.id}"


async def _wait_for_reconnect(
    source: ConnectionSource,
    settings: WorkerSettings,
    stop: asyncio.Event,
    attempt: int,
    metrics: WorkerMetrics | None,
) -> bool:
    """Back off exponentially on DB loss, check pool recovery, and return True once reconnected."""
    if metrics is not None:
        metrics.set_db_connected(False)
        metrics.record_reconnect()
    try:
        delay = min(settings.reconnect_max_delay, ldexp(settings.reconnect_initial_delay, max(0, attempt - 1)))
    except OverflowError:
        delay = settings.reconnect_max_delay
    logger.warning("slow_lane_db_reconnect", attempt=attempt, backoff_seconds=round(delay, 3))
    try:
        await asyncio.wait_for(stop.wait(), timeout=delay)
        return False
    except TimeoutError:
        pass
    if stop.is_set():
        return False
    try:
        if isinstance(source, AsyncConnectionPool):
            await source.check()
        async with _borrow(source, acquire_timeout=5.0) as connection:
            await connection.execute("SELECT 1")
    except Exception as error:  # noqa: BLE001 - retry on next backoff step
        logger.warning("slow_lane_db_reconnect_probe_failed", error_type=type(error).__name__)
        return False
    if metrics is not None:
        metrics.set_db_connected(True)
    logger.info("slow_lane_db_reconnected", attempts=attempt)
    return True


async def serve(
    source: ConnectionSource,
    settings: WorkerSettings,
    stop: asyncio.Event,
    *,
    once: bool = False,
    metrics: WorkerMetrics | None = None,
) -> int:
    """The loop. Finishes in-flight jobs when ``stop`` is set, then returns: that is the graceful stop.

    When given an :class:`AsyncConnectionPool`, processes up to ``settings.concurrency`` tenants concurrently with
    automatic exponential-backoff reconnect recovery on database disconnects (``V2-D144``). Single-connection callers
    remain supported sequentially.

    Expired leases are returned on start-up **and on every idle cycle**, so a job leased by a worker that died is
    picked up within one poll interval by whichever worker is still alive, rather than at the next restart.
    """
    pooled = isinstance(source, AsyncConnectionPool)
    if metrics is not None:
        metrics.set_concurrency_limit(settings.concurrency if pooled else 1)

    reconnect_attempts = 0
    if await _recover(source, settings, metrics=metrics):
        if once:
            return 1
        while not stop.is_set():
            reconnect_attempts += 1
            if await _wait_for_reconnect(source, settings, stop, reconnect_attempts, metrics):
                reconnect_attempts = 0
                await _recover(source, settings, metrics=metrics)
                break
    elif metrics is not None:
        metrics.set_db_connected(True)

    while not stop.is_set():
        users = await _active_users(source, settings)
        worked = 0
        db_lost = False

        if pooled and settings.concurrency > 1 and len(users) > 1:
            semaphore = asyncio.Semaphore(settings.concurrency)

            async def _run_tenant(user: str, sem: asyncio.Semaphore = semaphore) -> tuple[bool, bool]:
                async with sem:
                    if stop.is_set():
                        return False, False
                    try:
                        outcome = await run_once(source, user, settings, metrics=metrics)
                        return outcome not in ("idle", "unreconciled"), False
                    except Exception as error:  # noqa: BLE001 - isolate tenant error or signal DB reconnect
                        if _is_db_connection_error(error):
                            logger.warning("slow_lane_db_connection_lost", error_type=type(error).__name__)
                            return False, True
                        logger.warning("slow_lane_tick_failed", user_id=user, error_type=type(error).__name__)
                        return False, False

            results = await asyncio.gather(*(_run_tenant(user) for user in users))
            worked = sum(int(did_work) for did_work, _ in results)
            db_lost = any(lost for _, lost in results)
        else:
            for user in users:
                if stop.is_set():
                    break
                try:
                    outcome = await run_once(source, user, settings, metrics=metrics)
                except Exception as error:  # noqa: BLE001 - one bad tick must not stop the worker
                    if _is_db_connection_error(error):
                        logger.warning("slow_lane_db_connection_lost", error_type=type(error).__name__)
                        db_lost = True
                        break
                    logger.warning("slow_lane_tick_failed", user_id=user, error_type=type(error).__name__)
                    continue
                worked += outcome not in ("idle", "unreconciled")

        if db_lost:
            if once:
                return 1
            reconnect_attempts += 1
            if await _wait_for_reconnect(source, settings, stop, reconnect_attempts, metrics):
                reconnect_attempts = 0
            continue

        reconnect_attempts = 0
        if metrics is not None:
            metrics.set_db_connected(True)
            metrics.mark_poll()

        if once:
            break
        if not worked:
            if await _recover(source, settings, metrics=metrics):
                reconnect_attempts += 1
                if await _wait_for_reconnect(source, settings, stop, reconnect_attempts, metrics):
                    reconnect_attempts = 0
                continue
            try:
                await asyncio.wait_for(stop.wait(), timeout=settings.idle_poll)
            except TimeoutError:
                pass
    logger.info("slow_lane_stopped")
    return 0


async def _recover(
    source: ConnectionSource,
    settings: WorkerSettings,
    *,
    metrics: WorkerMetrics | None = None,
) -> bool:
    """Recover expired leases for configured tenants. Returns ``True`` if a DB disconnect interrupted recovery."""
    for user in await _active_users(source, settings):
        try:
            async with _borrow(source) as connection:
                recovered = await recover_stale(connection, user, schema_name=settings.schema, role=settings.role)
            if metrics is not None and recovered:
                metrics.record_recoveries(recovered)
        except Exception as error:  # noqa: BLE001 - recovery failing must not stop the loop; the probe will see it
            if _is_db_connection_error(error):
                logger.warning("slow_lane_recovery_db_lost", error_type=type(error).__name__)
                return True
            logger.warning("slow_lane_recovery_failed", user_id=user, error_type=type(error).__name__)
    return False


def settings_from_environment(environment: Mapping[str, str]) -> WorkerSettings:
    """Build the worker from ``CME_*`` variables. Every failure names a variable and never its value.

    The adapters are constructed here, from ``integrations``, so the loop above stays provider-free; this is the same
    split ``host.service.settings_from_environment`` makes.
    """
    from custom_memory_engine.api.entry import EntryError
    from custom_memory_engine.host.service import embedder_from_environment
    from custom_memory_engine.integrations.openai_compatible import (
        OpenAiCompatibleAdjudicator,
        OpenAiCompatibleEntityAdjudicator,
        OpenAiCompatibleExtractor,
    )
    from custom_memory_engine.integrations.provider import ProviderCircuit, client_for

    def required(name: str) -> str:
        value = environment.get(name, "").strip()
        if not value:
            raise ValueError(f"{name.lower()}_required")
        return value

    def parse_int(name: str, default: str) -> int:
        raw = environment.get(name, default).strip() or default
        try:
            return int(raw)
        except ValueError:
            raise ValueError(f"{name.lower()}_invalid") from None

    def parse_optional_int(name: str) -> int | None:
        raw = environment.get(name, "").strip()
        if not raw:
            return None
        try:
            return int(raw)
        except ValueError:
            raise ValueError(f"{name.lower()}_invalid") from None

    def parse_float(name: str, default: str) -> float:
        raw = environment.get(name, default).strip() or default
        try:
            return float(raw)
        except ValueError:
            raise ValueError(f"{name.lower()}_invalid") from None

    raw_users = environment.get("CME_WORKER_USERS", "").strip()
    users = tuple(dict.fromkeys(item.strip() for item in raw_users.split(",") if item.strip()))
    if not users:
        raise ValueError("cme_worker_users_required")
    if "*" in users:
        raise ValueError("cme_worker_users_wildcard_unsupported")
    protocol = environment.get("CME_LLM_PROTOCOL") or None
    base_url, api_key = required("CME_LLM_BASE_URL"), required("CME_LLM_API_KEY")
    extractor_model = required("CME_EXTRACTOR_MODEL")
    adjudicator_model = environment.get("CME_ADJUDICATOR_MODEL", "").strip() or extractor_model
    # Selected separately: entity adjudication is scored by its false merges, and the model that wins
    # relation adjudication is not the one that merges least. Defaults to the relation adjudicator when unset.
    entity_model = environment.get("CME_ENTITY_ADJUDICATOR_MODEL", "").strip() or adjudicator_model

    circuit = ProviderCircuit()

    def client(model: str) -> object:
        return client_for(
            circuit=circuit,
            base_url=base_url,
            api_key=api_key,
            model=model,
            protocol=protocol,
            require_exact_model=environment.get("CME_LLM_REQUIRE_EXACT_MODEL", "0") == "1",
        )

    try:
        embedder = embedder_from_environment(environment)
    except EntryError as error:
        raise ValueError(error.detail or error.code) from None
    adjudicating = environment.get("CME_ADJUDICATE", "1").strip() not in {"0", "false", "no"}
    preference_recall = environment.get("CME_SELF_PREFERENCE_RECALL", "0").strip().lower() in {"1", "true", "yes"}
    contextual_preferences = environment.get("CME_CONTEXTUAL_PREFERENCE_EXTRACTION", "0").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    prompt_version = environment.get("CME_EXTRACTOR_PROMPT_VERSION", "extract-v3")
    if contextual_preferences:
        prompt_version = "extract-v6-contextual-preference"
    return WorkerSettings(
        spend=SpendPolicy.from_environment(environment),
        role=required("CME_RUNTIME_ROLE"),
        users=users,
        schema=environment.get("CME_SCHEMA", "cme_engine"),
        extractor=OpenAiCompatibleExtractor(
            client(extractor_model),  # type: ignore[arg-type]
            prompt_version=prompt_version,
        ),
        embedder=embedder,
        adjudicator=OpenAiCompatibleAdjudicator(client(adjudicator_model)) if adjudicating else None,  # type: ignore[arg-type]
        entity_adjudicator=(
            OpenAiCompatibleEntityAdjudicator(client(entity_model)) if adjudicating else None  # type: ignore[arg-type]
        ),
        include_current_self_preferences=preference_recall and adjudicating,
        contextual_preference_extraction=prompt_version == "extract-v6-contextual-preference",
        idle_poll=parse_float("CME_WORKER_IDLE_POLL", "5"),
        concurrency=parse_int("CME_WORKER_CONCURRENCY", "2"),
        pool_min=parse_int("CME_WORKER_POOL_MIN", "1"),
        pool_max=parse_optional_int("CME_WORKER_POOL_MAX"),
        reconnect_initial_delay=parse_float("CME_WORKER_RECONNECT_INITIAL_SECONDS", "0.5"),
        reconnect_max_delay=parse_float("CME_WORKER_RECONNECT_MAX_SECONDS", "30"),
        http_host=environment.get("CME_WORKER_HOST", "127.0.0.1").strip() or "127.0.0.1",
        http_port=parse_int("CME_WORKER_PORT", "8101"),
    )

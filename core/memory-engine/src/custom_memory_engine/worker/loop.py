"""Claim, ask, write: one slow-lane job at a time, under the tenant's own role."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass

import structlog
from psycopg import AsyncConnection, sql
from psycopg.rows import tuple_row

from custom_memory_engine.clock import ClockTick
from custom_memory_engine.deletion.closure import current_deletion_epoch, require_current_deletion_epoch
from custom_memory_engine.deletion.markers import RestoreNotReconciled, TurnErased, turn_is_erased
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
from custom_memory_engine.semantic.slow_lane import JobFailure, claim_one, complete_one, recover_stale

logger = structlog.get_logger(__name__)

#: The job kinds this worker serves. ``index_rebuild`` is enqueued by ``rebuild_index``; a worker claiming
#: only extraction would leave every maintenance job queued for ever.
KINDS = ("semantic_extraction", JOB_KIND)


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


async def run_once(connection: AsyncConnection, user_id: str, settings: WorkerSettings) -> str:
    """One claim and the work it names. Returns ``idle`` or ``<status>:<job id>``, for the log and for a test.

    Nothing is *run* in a restored database the erasure journal has not been replayed into (``T-46``): the
    backup still holds the turns and jobs of deletions made after it, and extracting them would re-derive what was
    deleted. A claimed job is put back without spending an attempt, and this answers ``unreconciled`` until
    ``scripts/erasure_journal.py replay`` records this database.
    """
    try:
        job = await claim_one(
            connection, user_id, schema_name=settings.schema, kinds=KINDS, role=settings.role, require_reconciled=True
        )
    except RestoreNotReconciled:
        logger.warning("slow_lane_restore_not_reconciled", user_id=user_id)
        return "unreconciled"
    if job is None:
        return "idle"
    if job.kind == JOB_KIND:
        return await _rebuild(connection, user_id, job, settings)
    return await _extract(connection, user_id, job, settings)


async def _fail(
    connection: AsyncConnection, user_id: str, job: Job, settings: WorkerSettings, error: Exception
) -> str:
    """Record a failure that happened *before* the write, with the same backoff and dead-letter rule as one during it.

    Without this an extraction that raised (a provider outage, a malformed answer) left its job ``running`` until the
    lease expired ten minutes later, and the attempt budget was spent on waiting rather than on retrying.
    """

    async def reraise(conn: AsyncConnection, claimed: Job, tick: ClockTick) -> None:
        del conn, claimed, tick
        raise error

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
    """Load recent preceding turns in the same session for pronoun and coreference resolution."""
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL(
                "SELECT role, content FROM {t} "
                "WHERE user_id = %s AND session_id = %s AND sequence_no < %s "
                "ORDER BY sequence_no DESC LIMIT %s"
            ).format(t=sql.Identifier(schema, "turn")),
            (turn.user_id, turn.session_id, turn.sequence_no, limit),
        )
        rows = await cursor.fetchall()
    return tuple(f"{role}: {content}" for role, content in reversed(rows))


async def _active_users(connection: AsyncConnection, settings: WorkerSettings) -> tuple[str, ...]:
    """Return configured users, or dynamically discover tenants with pending/running jobs when ``users`` is empty."""
    if settings.users:
        return settings.users
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL(
                "SELECT DISTINCT user_id FROM {j} WHERE kind = ANY(%s) AND status IN ('queued', 'running') "
                "ORDER BY user_id"
            ).format(j=sql.Identifier(settings.schema, "job")),
            (list(KINDS),),
        )
        return tuple(str(row[0]) for row in await cursor.fetchall())


async def _extract(connection: AsyncConnection, user_id: str, job: Job, settings: WorkerSettings) -> str:
    """``semantic_extraction``: read the turn, call every model with no transaction open, then write."""
    if job.turn_id is None:
        return await _fail(connection, user_id, job, settings, LookupError("job_without_turn"))
    scope = f"/u/{user_id}/"
    try:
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
                async with tenant_scope(connection, user_id, role=settings.role):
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
        return await _fail(connection, user_id, job, settings, failure)
    except Exception as error:  # noqa: BLE001 - a failed job is data, recorded with backoff
        return await _fail(connection, user_id, job, settings, error)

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

    result = await complete_one(connection, user_id, job, write, schema_name=settings.schema, role=settings.role)
    return f"{result.status}:{job.id}"


async def _rebuild(connection: AsyncConnection, user_id: str, job: Job, settings: WorkerSettings) -> str:
    """``rebuild_index``: two shapes that cannot share a transaction boundary.

    ``fts``/``vector`` run ``REINDEX... CONCURRENTLY``, which PostgreSQL refuses inside a transaction block and which
    needs the index *owner*, so it runs on the worker's own autocommit connection as the connecting role — maintenance
    is the one thing the restricted role cannot do — and the job is then completed by a writer with nothing to write.
    ``closure_hash`` recomputes a derived column, so it runs inside the job's tenant transaction like other writes.
    """
    payload = job.payload if isinstance(job.payload, dict) else {}
    try:
        index = logical_index(payload.get("index"))
    except Exception as error:  # noqa: BLE001 - a malformed payload is a failed job, not a crashed worker
        return await _fail(connection, user_id, job, settings, error)
    if index == "closure_hash":

        async def reseal(conn: AsyncConnection, claimed: Job, tick: ClockTick) -> None:
            del tick
            await perform_inline(conn, claimed, schema_name=settings.schema)

        result = await complete_one(connection, user_id, job, reseal, schema_name=settings.schema, role=settings.role)
        return f"{result.status}:{job.id}"
    try:
        outcome = await reindex_concurrently(connection, index, schema_name=settings.schema)
    except Exception as error:  # noqa: BLE001
        return await _fail(connection, user_id, job, settings, error)
    logger.info("index_rebuild_completed", index=index, rebuilt=len(outcome.rebuilt), absent=len(outcome.absent))

    async def nothing(conn: AsyncConnection, claimed: Job, tick: ClockTick) -> None:
        del conn, claimed, tick

    result = await complete_one(connection, user_id, job, nothing, schema_name=settings.schema, role=settings.role)
    return f"{result.status}:{job.id}"


async def serve(
    connection: AsyncConnection, settings: WorkerSettings, stop: asyncio.Event, *, once: bool = False
) -> int:
    """The loop. Finishes the job in hand when ``stop`` is set, then returns: that is the graceful stop.

    Expired leases are returned on start-up **and on every idle cycle**, so a job leased by a worker that died is
    picked up within one poll interval by whichever worker is still alive, rather than at the next restart.
    """
    await _recover(connection, settings)
    while not stop.is_set():
        worked = 0
        for user in await _active_users(connection, settings):
            if stop.is_set():
                break
            try:
                outcome = await run_once(connection, user, settings)
            except Exception as error:  # noqa: BLE001 - one bad tick must not stop the worker
                logger.warning("slow_lane_tick_failed", user_id=user, error_type=type(error).__name__)
                continue
            worked += outcome not in ("idle", "unreconciled")
        if once:
            break
        if not worked:
            await _recover(connection, settings)
            try:
                await asyncio.wait_for(stop.wait(), timeout=settings.idle_poll)
            except TimeoutError:
                pass
    logger.info("slow_lane_stopped")
    return 0


async def _recover(connection: AsyncConnection, settings: WorkerSettings) -> None:
    for user in await _active_users(connection, settings):
        try:
            await recover_stale(connection, user, schema_name=settings.schema, role=settings.role)
        except Exception as error:  # noqa: BLE001 - recovery failing must not stop the loop; the probe will see it
            logger.warning("slow_lane_recovery_failed", user_id=user, error_type=type(error).__name__)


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
    from custom_memory_engine.integrations.provider import client_for

    def required(name: str) -> str:
        value = environment.get(name, "").strip()
        if not value:
            raise ValueError(f"{name.lower()}_required")
        return value

    raw_users = environment.get("CME_WORKER_USERS", "").strip()
    if raw_users == "*":
        users: tuple[str, ...] = ()
    else:
        users = tuple(item.strip() for item in raw_users.split(",") if item.strip())
        if not users:
            raise ValueError("cme_worker_users_required")
    protocol = environment.get("CME_LLM_PROTOCOL") or None
    base_url, api_key = required("CME_LLM_BASE_URL"), required("CME_LLM_API_KEY")
    extractor_model = required("CME_EXTRACTOR_MODEL")
    adjudicator_model = environment.get("CME_ADJUDICATOR_MODEL", "").strip() or extractor_model
    # Selected separately: entity adjudication is scored by its false merges, and the model that wins
    # relation adjudication is not the one that merges least. Defaults to the relation adjudicator when unset.
    entity_model = environment.get("CME_ENTITY_ADJUDICATOR_MODEL", "").strip() or adjudicator_model

    def client(model: str) -> object:
        return client_for(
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
        idle_poll=float(environment.get("CME_WORKER_IDLE_POLL", "5")),
    )

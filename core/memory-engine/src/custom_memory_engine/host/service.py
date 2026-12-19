"""The host's engine service: one pooled connection per call, one fully wired engine per call.

``Runtime`` is deliberately one connection — a call's whole read set, its clock watermark and its row-level security
live in a transaction — so the host cannot hold "an engine" as a process-wide singleton. It holds a **pool**, and each
request takes a connection, builds the deployment's wiring on it, calls, and puts it back. That is cheap (wiring builds
a dict of bound methods) and it is the only shape that keeps the connection-scoped guarantees intact.

**Deployment keys are process-wide, not per-connection.** ``provenance_key`` signs evidence and ``deletion_key``
digests receipt targets; if they were generated per connection, a receipt issued by one request would not verify in
the next.
They are read once at start-up from ``CME_PROVENANCE_KEY`` / ``CME_DELETION_RECEIPT_KEY`` and passed to every
``Runtime``, so a restart with the same environment reproduces the same signatures.
"""

from __future__ import annotations

import os
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from math import isfinite

import structlog
from psycopg import AsyncConnection, sql
from psycopg_pool import AsyncConnectionPool
from pydantic import ValidationError

from custom_memory_engine.api.entry import CallerContext, Credential, Engine, EntryError
from custom_memory_engine.api.refine import ResultStore
from custom_memory_engine.api.runtime import Runtime
from custom_memory_engine.api.wiring import wire_engine
from custom_memory_engine.deletion.markers import MarkerError, RestoreNotReconciled, is_reconciled
from custom_memory_engine.engine.cost import CostStore
from custom_memory_engine.engine.deletion import RECEIPT_KEY_ENV
from custom_memory_engine.engine.export import parse_selector
from custom_memory_engine.engine.hybrid import JUDGE_RELEVANCE_FLOOR, RecallError, RelevanceJudge, slot_for_dimension
from custom_memory_engine.engine.staleness import ClosureCache
from custom_memory_engine.host.credentials import HostCredentials
from custom_memory_engine.host.limits import ConcurrencyLimiter, RateLimiter, ResourceLimitError
from custom_memory_engine.host.metrics import HostMetrics
from custom_memory_engine.profile import Profile, ProfileError, resolve_profile
from custom_memory_engine.queue.telemetry import OperationalTelemetry, read_operational_telemetry
from custom_memory_engine.scope.access import Selector, resolve_read_set
from custom_memory_engine.scope.paths import MAX_READ_SCOPE_PREFIXES, ScopeError, user_scope
from custom_memory_engine.scope.provenance import ProvenanceKey
from custom_memory_engine.semantic.contracts import Embedder

logger = structlog.get_logger(__name__)

PROVENANCE_KEY_ENV = "CME_PROVENANCE_KEY"
PROFILE_ENV = "CME_PROFILE"
DEV_MODE_ENV = "CME_HOST_DEV_MODE"
RATE_LIMIT_RPS_ENV = "CME_HOST_RATE_LIMIT_RPS"
#: How many selectors one call may name. Matches ``API_V2.md`` §6 (``MAX_SELECTORS = 16``, ``V2-D141``).
MAX_READ_SELECTORS = MAX_READ_SCOPE_PREFIXES

#: Wire-protocol version headers (``V2-D17``). The URL carries the major version (``/v1/call``), and the
#: ``X-CME-API-Version`` header lets a caller negotiate the same major version explicitly. Every ``/v1/call``
#: response advertises the negotiated version; an unsupported version is refused fail-closed, never guessed.
API_VERSION = "1"
API_VERSION_HEADER = "X-CME-API-Version"
DEPRECATION_HEADER = "Deprecation"
SUNSET_HEADER = "Sunset"
SUPPORTED_API_VERSIONS: frozenset[str] = frozenset({API_VERSION})
#: ``V2-D17`` minimum deprecation window: 90 days or one minor release, whichever is longer.
MIN_DEPRECATION_WINDOW = timedelta(days=90)


def negotiate_api_version(requested: str | None) -> str:
    """Resolve an optional ``X-CME-API-Version`` request header to a supported canonical version.

    An absent header means the route's major version. A present header must name a supported major version exactly
    (an optional leading ``v`` mirrors the URL prefix). Anything else fails closed with ``validation_error`` and the
    static detail ``api_version_unsupported`` — an unknown version is never silently downgraded to the current one.
    """
    if requested is None:
        return API_VERSION
    if isinstance(requested, str):
        candidate = requested.strip()
        normalized = candidate[1:] if candidate[:1] in ("v", "V") else candidate
        if normalized in SUPPORTED_API_VERSIONS:
            return normalized
    raise EntryError("validation_error", "api_version_unsupported")


def version_response_headers(
    version: str = API_VERSION,
    *,
    deprecated_at: datetime | None = None,
    sunset_at: datetime | None = None,
) -> dict[str, str]:
    """The response headers for one wire version: its version, plus ``Deprecation`` / ``Sunset`` when announced.

    ``Deprecation`` uses the RFC 9745 structured-field date (``@<unix seconds>``) and ``Sunset`` the RFC 8594
    HTTP-date. When only one end of the window is configured the other is derived from the policy's 90-day minimum,
    so a deprecated deployment always announces both headers.
    """
    headers = {API_VERSION_HEADER: version}
    if deprecated_at is None and sunset_at is None:
        return headers
    if deprecated_at is None:
        assert sunset_at is not None
        deprecated_at = sunset_at - MIN_DEPRECATION_WINDOW
    if sunset_at is None:
        sunset_at = deprecated_at + MIN_DEPRECATION_WINDOW
    headers[DEPRECATION_HEADER] = f"@{int(deprecated_at.astimezone(UTC).timestamp())}"
    headers[SUNSET_HEADER] = format_datetime(sunset_at.astimezone(UTC), usegmt=True)
    return headers


class _InstrumentedEmbedder:
    """Thin proxy recording embedder degradations into :class:`HostMetrics` without altering engine fallback."""

    def __init__(self, inner: Embedder, metrics: HostMetrics) -> None:
        self._inner = inner
        self._metrics = metrics

    @property
    def model(self) -> str:
        return self._inner.model

    @property
    def dimensions(self) -> int:
        return self._inner.dimensions

    async def embed(self, texts: Sequence[str], *, query: bool = False) -> Sequence[Sequence[float]]:
        try:
            vectors = await self._inner.embed(texts, query=query)
        except Exception:
            self._metrics.record_degradation("embedder")
            raise
        if len(vectors) != len(texts) or any(len(vector) != self._inner.dimensions for vector in vectors):
            self._metrics.record_degradation("embedder")
        elif vectors:
            try:
                slot_for_dimension(len(vectors[0]))
            except RecallError:
                self._metrics.record_degradation("embedder")
        return vectors


class _InstrumentedJudge:
    """Thin proxy recording relevance-judge degradations into :class:`HostMetrics` without altering fallback."""

    def __init__(self, inner: RelevanceJudge, metrics: HostMetrics) -> None:
        self._inner = inner
        self._metrics = metrics

    @property
    def model(self) -> str:
        return self._inner.model

    async def relevance(self, query: str, documents: Sequence[str]) -> Sequence[float]:
        try:
            scores = await self._inner.relevance(query, documents)
        except Exception:
            self._metrics.record_degradation("judge")
            raise
        if len(scores) != len(documents) or not all(isfinite(float(value)) for value in scores):
            self._metrics.record_degradation("judge")
        return scores


@dataclass(frozen=True, slots=True)
class HostSettings:
    """Everything the host needs that is not a request. Read once, at start-up, and validated there."""

    dsn: str
    role: str
    schema_name: str = "cme_engine"
    profile: Profile | None = None
    tau_confidence: float = 0.90
    tau_coverage: float = 0.60
    max_body_bytes: int = 1_048_576
    pool_min: int = 1
    pool_max: int = 8
    rate_limit_rps: float = 0.0
    rate_limit_burst: int = 20
    max_inflight: int = 6
    per_principal_max_inflight: int | None = None
    inflight_acquire_timeout: float = 0.05
    # `repr=False`: a settings object reaches tracebacks and log lines, and these are the deployment's signing keys.
    provenance_key: bytes | None = field(default=None, repr=False)
    deletion_key: bytes | None = field(default=None, repr=False)
    #: The dense arm's query embedder. ``None`` leaves the engine lexical-only, which is honest: it
    #: ranks by the two language-agnostic arms rather than pretending a vector it does not have.
    embedder: Embedder | None = None
    #: Optional relevance judge. ``None`` returns the fused page unjudged; when configured, near-misses are filtered.
    #: deployments do; with one, a question nothing answers comes back empty. Both the judge and its floor are set by
    #: the same model, so a deployment that swaps the model must re-derive the floor (``reports/retrieval``).
    judge: RelevanceJudge | None = None
    judge_floor: float = JUDGE_RELEVANCE_FLOOR
    #: Explicitly opt into dev mode (relaxes startup requirement for persistent ``CME_PROVENANCE_KEY``).
    dev_mode: bool = False
    enqueue_extraction: bool = False
    #: ``V2-D17`` deprecation window for the current wire major version. Set both (or either, with the policy's
    #: 90-day minimum deriving the other) to announce deprecation via ``Deprecation`` / ``Sunset`` response headers.
    api_deprecation: datetime | None = None
    api_sunset: datetime | None = None

    def __post_init__(self) -> None:
        if isinstance(self.pool_min, bool) or self.pool_min < 1:
            raise EntryError("validation_error", "pool_min_invalid")
        if isinstance(self.pool_max, bool) or self.pool_max < self.pool_min:
            raise EntryError("validation_error", "pool_max_invalid")
        if isinstance(self.max_inflight, bool) or self.max_inflight < 1:
            raise EntryError("validation_error", "max_inflight_invalid")
        if self.pool_max < self.max_inflight + 1:
            # Reserve at least one pool connection so `/healthz` and `/metrics` are never starved by request traffic.
            raise EntryError("validation_error", "pool_max_must_exceed_max_inflight")
        if self.per_principal_max_inflight is None:
            # Default below `max_inflight` when >= 2 slots exist so one saturated caller cannot starve a second caller.
            object.__setattr__(self, "per_principal_max_inflight", max(1, self.max_inflight - 1))
        elif (
            isinstance(self.per_principal_max_inflight, bool)
            or self.per_principal_max_inflight < 1
            or self.per_principal_max_inflight > self.max_inflight
        ):
            raise EntryError("validation_error", "per_principal_max_inflight_invalid")
        if isinstance(self.rate_limit_rps, bool) or not isfinite(self.rate_limit_rps) or self.rate_limit_rps < 0.0:
            raise EntryError("validation_error", "rate_limit_rps_invalid")
        if isinstance(self.rate_limit_burst, bool) or self.rate_limit_burst < 1:
            raise EntryError("validation_error", "rate_limit_burst_invalid")
        if (
            isinstance(self.inflight_acquire_timeout, bool)
            or not isfinite(self.inflight_acquire_timeout)
            or self.inflight_acquire_timeout < 0.0
        ):
            raise EntryError("validation_error", "inflight_timeout_invalid")
        if isinstance(self.max_body_bytes, bool) or self.max_body_bytes < 1:
            raise EntryError("validation_error", "max_body_bytes_invalid")
        if (
            isinstance(self.tau_confidence, bool)
            or not isfinite(self.tau_confidence)
            or not (0.0 < self.tau_confidence <= 1.0)
        ):
            raise EntryError("validation_error", "tau_confidence_invalid")
        if isinstance(self.dev_mode, bool) is False:
            raise EntryError("validation_error", "dev_mode_invalid")
        if not self.dev_mode and self.provenance_key is None:
            raise EntryError("validation_error", "cme_provenance_key_required")
        if (
            isinstance(self.tau_coverage, bool)
            or not isfinite(self.tau_coverage)
            or not (0.0 <= self.tau_coverage <= 1.0)
        ):
            raise EntryError("validation_error", "tau_coverage_invalid")
        for attribute in ("api_deprecation", "api_sunset"):
            value = getattr(self, attribute)
            if value is None:
                continue
            if not isinstance(value, datetime):
                raise EntryError("validation_error", f"{attribute}_invalid")
            normalized = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
            object.__setattr__(self, attribute, normalized)


class HostService:
    """The pool plus the per-call wiring. One instance per process, opened and closed by the ASGI lifespan."""

    def __init__(self, settings: HostSettings, credentials: HostCredentials) -> None:
        self.settings = settings
        self.credentials = credentials
        self._pool: AsyncConnectionPool | None = None
        # Read state that must outlive one request (each request gets a freshly wired engine on its own pooled
        # connection): the result handles `refine` drills into and the per-caller cost records `cost` reports. Both
        # stores are caller-scoped internally, so sharing them across requests shares nothing across principals.
        self._results = ResultStore()
        self._costs = CostStore()
        self._closures = ClosureCache()
        self.metrics = HostMetrics()
        self.rate_limiter = RateLimiter(settings.rate_limit_rps, settings.rate_limit_burst)
        self.concurrency_limiter = ConcurrencyLimiter(
            settings.max_inflight,
            per_principal_max_inflight=settings.per_principal_max_inflight,
            acquire_timeout=settings.inflight_acquire_timeout,
        )
        self._embedder: Embedder | None = (
            _InstrumentedEmbedder(settings.embedder, self.metrics) if settings.embedder is not None else None
        )
        self._judge: RelevanceJudge | None = (
            _InstrumentedJudge(settings.judge, self.metrics) if settings.judge is not None else None
        )
        # Keep one process-wide fallback provenance key when dev_mode=True and no key was configured, so
        # opaque handles stay consistent across requests within one dev process instead of changing per request.
        self._provenance_key: ProvenanceKey = (
            ProvenanceKey(settings.provenance_key)
            if settings.provenance_key is not None
            else ProvenanceKey(os.urandom(32))
        )

    @property
    def is_started(self) -> bool:
        """Whether the database connection pool has been opened."""
        return self._pool is not None

    def negotiate_api_version(self, requested: str | None) -> str:
        """Resolve the request's optional version header; ``validation_error/api_version_unsupported`` fails closed."""
        return negotiate_api_version(requested)

    def version_headers(self, version: str = API_VERSION) -> dict[str, str]:
        """Response headers advertising ``version`` and, when configured, its deprecation window (``V2-D17``)."""
        return version_response_headers(
            version,
            deprecated_at=self.settings.api_deprecation,
            sunset_at=self.settings.api_sunset,
        )

    @classmethod
    async def open(cls, settings: HostSettings, credentials: HostCredentials) -> HostService:
        """Build **and** start: the constructor stays side-effect free so a test can inspect settings first."""
        service = cls(settings, credentials)
        await service.start()
        return service

    async def _configure(self, connection: AsyncConnection) -> None:
        """Session settings every pooled connection needs: the schema search path, and UTC.

        Only identity-free settings: `app.user_id` and the runtime role are set per transaction by ``tenant_scope``,
        and a session-level default would hand the next request on this connection the previous caller's identity.
        """
        await connection.execute(
            sql.SQL("SET search_path TO {}, public").format(sql.Identifier(self.settings.schema_name))
        )
        await connection.execute("SET timezone = 'UTC'")

    async def start(self) -> None:
        """Open the pool. Idempotent, so a lifespan hook and a test can both call it."""
        if self._pool is not None:
            return
        settings = self.settings
        self._pool = AsyncConnectionPool(
            settings.dsn,
            min_size=settings.pool_min,
            max_size=settings.pool_max,
            open=False,
            # Autocommit, because every engine write opens its own explicit transaction (`tenant_scope`) and requires
            # an idle connection to start from. Without it the configure callback leaves each connection INTRANS and
            # the pool discards it.
            kwargs={"autocommit": True},
            # `configure` sets only what is session-scoped and identity-free: the schema search path and the time zone.
            # It never sets `app.user_id` or a role, because those are per-transaction (`tenant_scope`) and a session
            # default would leak the previous caller's identity into the next request on the same connection.
            configure=self._configure,
        )
        try:
            await self._pool.open(wait=True, timeout=10.0)
            logger.info("host_pool_opened", pool_min=settings.pool_min, pool_max=settings.pool_max)
            if not await self._reconciled():
                raise RestoreNotReconciled
        except BaseException as error:
            await self.close()
            if isinstance(error, MarkerError):
                logger.error("host_restore_probe_failed", code=error.code)
            raise

    async def _reconciled(self) -> bool:
        """Whether the erasure journal was replayed into this database (read under the runtime role)."""
        assert self._pool is not None
        async with self._pool.connection(timeout=10.0) as connection, connection.transaction():
            await connection.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(self.settings.role)))
            return await is_reconciled(connection, schema_name=self.settings.schema_name)

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
            logger.info("host_pool_closed")

    # -- probes & metrics (bypass request concurrency semaphore using reserved pool capacity) -----------------

    async def probe_health(self) -> bool:
        """Verify database connectivity using reserved pool capacity, bypassing request concurrency bounds."""
        if self._pool is None:
            return True
        try:
            async with self._pool.connection(timeout=2.0) as connection:
                await connection.execute("SELECT 1")
            # a restore under a running host is not ready either, until the journal is replayed
            if not await self._reconciled():
                logger.warning("host_restore_not_reconciled")
                return False
        except Exception as error:  # noqa: BLE001 - readiness probe reports status only
            logger.warning("host_health_probe_failed", error_type=type(error).__name__)
            return False
        return True

    async def collect_operational_telemetry(self) -> OperationalTelemetry:
        """Read content-free queue, erasure-journal lag (``T-48``), and maintenance telemetry without ``BYPASSRLS``.

        Runs under ``SET LOCAL ROLE <runtime_role>`` against the migration-41 aggregate tables, which hold zero
        tenant identifiers and grant ``SELECT`` only to the restricted runtime role (``V2-D144``, ``T-45``). Any
        unreadable or unavailable section stays ``None`` so ``/metrics`` never renders a false zero.
        """
        if self._pool is None:
            return OperationalTelemetry()
        try:
            async with self._pool.connection(timeout=2.0) as connection:
                return await read_operational_telemetry(
                    connection,
                    schema_name=self.settings.schema_name,
                    role=self.settings.role,
                )
        except Exception as error:  # noqa: BLE001 - metrics scrape degrades gracefully
            logger.warning("host_metrics_telemetry_query_failed", error_type=type(error).__name__)
            return OperationalTelemetry()

    async def collect_queue_metrics(self) -> dict[tuple[str, str], int] | None:
        """Aggregate ``(kind, status)`` job counts without tenant identifiers or ``BYPASSRLS`` (``V2-D144``)."""
        return (await self.collect_operational_telemetry()).queue_counts

    # -- the call ---------------------------------------------------------------------------------------------

    async def call(
        self,
        credential: Credential,
        operation: str,
        arguments: Mapping[str, object],
        *,
        delegated: bool = False,
    ) -> object:
        """One operation, as ``credential``, under rate/concurrency bounds and row-level security.

        ``delegated`` marks a credential a delegating service token built for an end user. That end user
        has no operator to provision it, so its ``app_user`` row is created here, idempotently and as the user itself
        (the ``app_user`` policy admits only the session's own id). The limits key on the end user, so one busy user
        of a shared service cannot starve the others.
        """
        started = time.perf_counter()
        if self._pool is None:
            raise EntryError("internal_error")
        try:
            self.rate_limiter.check(credential.principal)
        except ResourceLimitError:
            logger.warning(
                "host_call_refused",
                operation=operation,
                tier=credential.tier,
                status=429,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            raise
        try:
            async with self.concurrency_limiter.acquire(credential.principal):
                async with self._pool.connection() as connection:
                    runtime = self._runtime(connection)
                    engine: Engine = wire_engine(
                        runtime,
                        profile=self.settings.profile,
                        tau_confidence=self.settings.tau_confidence,
                        tau_coverage=self.settings.tau_coverage,
                        embedder=self._embedder,
                        judge=self._judge,
                        judge_floor=self.settings.judge_floor,
                        results=self._results,
                        costs=self._costs,
                        closure_cache=self._closures,
                        enqueue_extraction=self.settings.enqueue_extraction,
                    )
                    if delegated:
                        await self._provision(runtime, credential.principal)
                    context = await self._context(engine, runtime, credential, arguments)
                    forward_args = {key: value for key, value in arguments.items() if key != "read_scopes"}
                    return await engine.call(context, operation, forward_args)
        except ResourceLimitError:
            logger.warning(
                "host_call_refused",
                operation=operation,
                tier=credential.tier,
                status=429,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            raise

    def _runtime(self, connection: AsyncConnection) -> Runtime:
        """A ``Runtime`` on this connection with the deployment's keys, so signatures verify across requests."""
        if self.settings.deletion_key is not None:
            return Runtime(
                connection,
                self.settings.role,
                self.settings.schema_name,
                provenance_key=self._provenance_key,
                deletion_key=self.settings.deletion_key,
            )
        return Runtime(
            connection,
            self.settings.role,
            self.settings.schema_name,
            provenance_key=self._provenance_key,
        )

    async def _context(
        self,
        engine: Engine,
        runtime: Runtime,
        credential: Credential,
        arguments: Mapping[str, object],
    ) -> CallerContext:
        """Build the caller: own namespace for writes, own namespace **plus** granted scopes for reads.

        The read set is computed from selectors the request may narrow but cannot widen::func:`resolve_read_set`
        intersects them with the caller's own namespace and the grants the database says are active, so naming a
        stranger's scope produces a `Denial` in the read set, never access. The grants are read *here*, from the
        database, and never from the request.
        """
        own = user_scope(credential.principal).text
        selectors = self._selectors(arguments, own)
        grants = await self._active_grants(runtime, credential.principal)
        try:
            read_set = resolve_read_set(credential.principal, selectors, grants)
        except ScopeError as error:
            if error.code == "read_prefix_limit_exceeded":
                raise EntryError("resource_limit", "read_prefix_limit_exceeded") from error
            raise EntryError("validation_error", "read_scope_invalid") from error
        del engine  # the conditions re-check every target; this only decides what the call may look at
        return CallerContext.from_credential(credential, write_scope=own, read_set=read_set)

    @staticmethod
    def _selectors(arguments: Mapping[str, object], own: str) -> list[Selector]:
        """The request's ``read_scopes`` if it named any, else the caller's own subtree.

        Accepts canonical path strings (``subtree``) as well as structured ``exact``, ``subtree``, and
        ``with_visibility`` selectors (``API_V2.md`` §6, ``V2-D141``). A selector is a *request*, not a permission:
        it is intersected with the caller's namespace and active grants. Exceeding ``MAX_READ_SELECTORS`` (16)
        raises ``resource_limit`` (``read_prefix_limit_exceeded``) with zero truncation (``T-16``).
        """
        named = arguments.get("read_scopes")
        if named is None:
            return [Selector.of(own)]
        if not isinstance(named, list) or not named:
            raise EntryError("validation_error", "read_scopes_invalid")
        if len(named) > MAX_READ_SELECTORS:
            raise EntryError("resource_limit", "read_prefix_limit_exceeded")
        selectors: list[Selector] = []
        for item in named:
            try:
                selectors.append(parse_selector(item))
            except ScopeError:
                raise EntryError("validation_error", "read_scopes_invalid") from None
        return selectors

    async def _provision(self, runtime: Runtime, principal: str) -> None:
        """Create ``principal``'s ``app_user`` row if it is absent. A no-op on every call after the first.

        Not cached in-process: a cache would have to be invalidated by an operator's out-of-band change, and the
        statement is one indexed ``INSERT... ON CONFLICT DO NOTHING`` on a primary key.
        """
        async with runtime.session(principal) as connection:
            await connection.execute(
                sql.SQL(
                    "INSERT INTO {u} (id, external_ref, created_at) VALUES (%s, %s, clock_now()) "
                    "ON CONFLICT DO NOTHING"
                ).format(u=runtime.table("app_user")),
                (principal, principal),
            )

    async def _active_grants(self, runtime: Runtime, principal: str) -> tuple[str, ...]:
        """Scopes other principals have granted this one, straight from ``scope_grant`` under RLS."""
        async with runtime.session(principal) as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(
                    sql.SQL(
                        "SELECT scope_path FROM {g} WHERE principal_id = %s AND revoked_at IS NULL ORDER BY scope_path"
                    ).format(g=runtime.table("scope_grant")),
                    (principal,),
                )
                rows = await cursor.fetchall()
        return tuple(str(row[0]) for row in rows)


def embedder_from_environment(environment: Mapping[str, str]) -> Embedder | None:
    """Select the host and worker embedder and verify its pgvector slot before serving traffic."""
    provider = environment.get("CME_EMBEDDING_PROVIDER", "onnx").strip()
    if provider == "onnx":
        from custom_memory_engine.integrations.onnx_embedder import OnnxEmbedder, assets_from_environment

        assets = assets_from_environment(dict(environment))
        if assets is None:
            return None
        embedder = OnnxEmbedder(assets)
    elif provider == "gemini":
        from custom_memory_engine.integrations.gemini_embedder import DEFAULT_DIMENSIONS, DEFAULT_MODEL, GeminiEmbedder

        try:
            dimensions = int(environment.get("CME_EMBEDDING_DIMENSIONS", str(DEFAULT_DIMENSIONS)))
        except ValueError:
            raise ValueError("cme_embedding_dimensions_invalid") from None
        embedder = GeminiEmbedder(
            api_key=environment.get("CME_GEMINI_API_KEY", "").strip(),
            model=environment.get("CME_EMBEDDING_MODEL", "").strip() or DEFAULT_MODEL,
            dimensions=dimensions,
        )
    else:
        raise ValueError("cme_embedding_provider_invalid")
    try:
        slot_for_dimension(embedder.dimensions)
    except RecallError:
        raise EntryError("validation_error", "embedding_dimensions_unsupported") from None
    return embedder


def judge_from_environment(environment: Mapping[str, str]) -> RelevanceJudge | None:
    """The deployment's relevance judge, or ``None`` when ``CME_RERANKER_ASSET`` is unset.

    The asset is validated at start-up for the same reason the embedder is: a missing file would otherwise surface as
    every read silently returning unfiltered candidates, which looks like a working engine with a precision problem
    rather than like a misconfiguration. The model itself loads on first use.
    """
    from custom_memory_engine.integrations.cross_encoder import OnnxCrossEncoder, assets_from_environment

    assets = assets_from_environment(dict(environment))
    return None if assets is None else OnnxCrossEncoder(assets)


def judge_floor_from_environment(environment: Mapping[str, str]) -> float:
    """The judge's operating point: the measured constant unless the deployment re-derived its own."""
    raw = environment.get("CME_RERANKER_FLOOR", "").strip()
    if not raw:
        return JUDGE_RELEVANCE_FLOOR
    try:
        value = float(raw)
    except ValueError:
        raise EntryError("validation_error", "cme_reranker_floor_invalid") from None
    if not isfinite(value):
        raise EntryError("validation_error", "cme_reranker_floor_invalid")
    return value


def profile_from_environment(environment: Mapping[str, str]) -> Profile | None:
    """Load the host's explicit ``Profile`` from ``CME_PROFILE``, or ``None`` when unset."""
    raw = environment.get(PROFILE_ENV, "").strip()
    if not raw:
        return None
    try:
        return resolve_profile(raw)
    except (ProfileError, ValidationError):
        raise EntryError("validation_error", "cme_profile_invalid") from None


def settings_from_environment(environment: Mapping[str, str] | None = None) -> HostSettings:
    """Read the host's configuration. Every failure names a variable and never its value."""
    env = dict(os.environ if environment is None else environment)

    def required(name: str) -> str:
        value = env.get(name, "").strip()
        if not value:
            raise EntryError("validation_error", f"{name.lower()}_required")
        return value

    def required_key(name: str) -> bytes:
        value = key(name)
        if value is None:
            raise EntryError("validation_error", f"{name.lower()}_required")
        return value

    def key(name: str) -> bytes | None:
        value = env.get(name, "").strip()
        if not value:
            return None
        if len(value) < 32:
            # A short HMAC key is a silent downgrade of every signature it produces.
            raise EntryError("validation_error", f"{name.lower()}_too_short")
        return value.encode("utf-8")

    def parse_int(name: str, default: str) -> int:
        raw = env.get(name, default).strip() or default
        try:
            return int(raw)
        except ValueError:
            raise EntryError("validation_error", f"{name.lower()}_invalid") from None

    def parse_float(name: str, default: str) -> float:
        raw = env.get(name, default).strip() or default
        try:
            return float(raw)
        except ValueError:
            raise EntryError("validation_error", f"{name.lower()}_invalid") from None

    def parse_bool(name: str, default: bool = False) -> bool:
        raw = env.get(name, "").strip().lower()
        if not raw:
            return default
        if raw in {"1", "true", "yes"}:
            return True
        if raw in {"0", "false", "no"}:
            return False
        raise EntryError("validation_error", f"{name.lower()}_invalid")

    dev_mode = parse_bool(DEV_MODE_ENV, default=False)
    rate_limit_rps = parse_float(RATE_LIMIT_RPS_ENV, "0.0")
    if rate_limit_rps == 0.0 and not dev_mode:
        logger.warning(
            "host_rate_limit_disabled",
            rate_limit_rps=0.0,
            dev_mode=False,
        )

    raw_per_principal = env.get("CME_HOST_PER_PRINCIPAL_MAX_INFLIGHT", "").strip()
    if not raw_per_principal:
        per_principal_max_inflight: int | None = None
    else:
        try:
            per_principal_max_inflight = int(raw_per_principal)
        except ValueError:
            raise EntryError("validation_error", "cme_host_per_principal_max_inflight_invalid") from None

    dsn = required("CME_DATABASE_URL")
    role = required("CME_RUNTIME_ROLE")
    provenance_key = key(PROVENANCE_KEY_ENV) if dev_mode else required_key(PROVENANCE_KEY_ENV)
    deletion_key = required_key(RECEIPT_KEY_ENV)

    return HostSettings(
        dsn=dsn,
        role=role,
        schema_name=env.get("CME_SCHEMA", "cme_engine").strip() or "cme_engine",
        profile=profile_from_environment(env),
        tau_confidence=parse_float("CME_TAU_CONFIDENCE", "0.90"),
        tau_coverage=parse_float("CME_TAU_COVERAGE", "0.60"),
        max_body_bytes=parse_int("CME_HOST_MAX_BODY_BYTES", "1048576"),
        pool_min=parse_int("CME_HOST_POOL_MIN", "1"),
        pool_max=parse_int("CME_HOST_POOL_MAX", "8"),
        rate_limit_rps=rate_limit_rps,
        rate_limit_burst=parse_int("CME_HOST_RATE_LIMIT_BURST", "20"),
        max_inflight=parse_int("CME_HOST_MAX_INFLIGHT", "6"),
        per_principal_max_inflight=per_principal_max_inflight,
        inflight_acquire_timeout=parse_float("CME_HOST_INFLIGHT_TIMEOUT_SECONDS", "0.05"),
        # Required in non-dev mode (`V2-D141`, `T-10`): a random key per restart breaks cross-request and
        # cross-restart opaque provenance handle stability.
        provenance_key=provenance_key,
        # required, never defaulted: `engine.deletion.default_receipt_key` invents a random key per process when this
        # is absent, and a digest made under a random key can never be matched by the erasure journal's replay (it
        # reads as "a target the backup never held") or by an idempotent retry after a restart. Refusing here is the
        # one place that failure is caught before it becomes silent.
        deletion_key=deletion_key,
        embedder=embedder_from_environment(env),
        judge=judge_from_environment(env),
        judge_floor=judge_floor_from_environment(env),
        dev_mode=dev_mode,
        enqueue_extraction=env.get("CME_ENQUEUE_SLOW_LANE", "0").strip().lower() in {"1", "true", "yes"},
    )


__all__ = [
    "API_VERSION",
    "API_VERSION_HEADER",
    "DEPRECATION_HEADER",
    "DEV_MODE_ENV",
    "MIN_DEPRECATION_WINDOW",
    "HostService",
    "HostSettings",
    "MAX_READ_SELECTORS",
    "PROFILE_ENV",
    "PROVENANCE_KEY_ENV",
    "RATE_LIMIT_RPS_ENV",
    "SUPPORTED_API_VERSIONS",
    "SUNSET_HEADER",
    "embedder_from_environment",
    "judge_floor_from_environment",
    "judge_from_environment",
    "negotiate_api_version",
    "profile_from_environment",
    "settings_from_environment",
    "version_response_headers",
]

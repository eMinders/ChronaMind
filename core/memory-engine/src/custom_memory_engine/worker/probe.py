"""HTTP ``/healthz`` and Prometheus ``/metrics`` probes for the slow-lane worker (``V2-D144``).

Privacy invariant: identical to :mod:`custom_memory_engine.host.metrics` — zero tenant identifiers, credentials,
or memory content ever appear in a health response or metric label.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from math import isfinite
from typing import TYPE_CHECKING, Any

import structlog
from psycopg import sql
from psycopg_pool import AsyncConnectionPool

from custom_memory_engine.deletion.markers import is_reconciled
from custom_memory_engine.host.metrics import (
    DEFAULT_DURATION_BUCKETS,
    FORBIDDEN_LABELS,
    PROMETHEUS_CONTENT_TYPE,
    _format_labels,
    _norm_token,
)
from custom_memory_engine.queue.health import QueueHealth, queue_health
from custom_memory_engine.queue.telemetry import OperationalTelemetry, read_operational_telemetry

if TYPE_CHECKING:
    from custom_memory_engine.worker.loop import WorkerSettings

logger = structlog.get_logger(__name__)

WORKER_METRIC_LABELS: dict[str, tuple[str, ...]] = {
    "cme_worker_jobs_total": ("kind", "outcome"),
    "cme_worker_job_duration_seconds": ("kind",),
    "cme_worker_inflight_jobs": (),
    "cme_worker_concurrency_limit": (),
    "cme_worker_db_connected": (),
    "cme_worker_db_reconnects_total": (),
    "cme_worker_recoveries_total": (),
    "cme_worker_last_poll_timestamp_seconds": (),
    "cme_worker_queue_due": (),
    "cme_worker_queue_stale_leases": (),
    "cme_worker_queue_oldest_due_seconds": (),
}

_ALLOWED_OUTCOMES = frozenset({"done", "retry", "dead_letter", "unreconciled", "error"})


def _norm_outcome(outcome: str) -> str:
    if outcome in _ALLOWED_OUTCOMES:
        return outcome
    if outcome == "idle":
        return "retry"
    return "error"


class WorkerMetrics:
    """Thread-safe in-memory Prometheus v0.0.4 collector for the slow-lane worker process."""

    def __init__(
        self,
        *,
        concurrency_limit: int = 1,
        buckets: tuple[float, ...] = DEFAULT_DURATION_BUCKETS,
    ) -> None:
        if not buckets or any(not isfinite(b) or b <= 0.0 for b in buckets):
            raise ValueError("histogram_buckets_must_be_positive_finite")
        if tuple(sorted(buckets)) != tuple(buckets):
            raise ValueError("histogram_buckets_must_be_sorted")
        for metric_name, label_names in WORKER_METRIC_LABELS.items():
            overlap = FORBIDDEN_LABELS.intersection(label_names)
            if overlap:
                raise ValueError(f"forbidden_metric_label:{metric_name}:{sorted(overlap)[0]}")
        self._buckets = buckets
        self._lock = threading.Lock()
        self._jobs: dict[tuple[str, str], int] = {}
        self._duration_buckets: dict[str, list[int]] = {}
        self._duration_sums: dict[str, float] = {}
        self._duration_counts: dict[str, int] = {}
        self._inflight = 0
        self._max_observed_inflight = 0
        self._concurrency_limit = max(1, int(concurrency_limit))
        self._db_connected = False
        self._db_reconnects = 0
        self._recoveries = 0
        self._last_poll_ts = 0.0

    @property
    def max_observed_inflight(self) -> int:
        with self._lock:
            return self._max_observed_inflight

    @property
    def db_reconnects(self) -> int:
        with self._lock:
            return self._db_reconnects

    def set_concurrency_limit(self, limit: int) -> None:
        with self._lock:
            self._concurrency_limit = max(1, int(limit))

    def inc_inflight(self) -> None:
        with self._lock:
            self._inflight += 1
            if self._inflight > self._max_observed_inflight:
                self._max_observed_inflight = self._inflight

    def dec_inflight(self) -> None:
        with self._lock:
            self._inflight = max(0, self._inflight - 1)

    def set_db_connected(self, connected: bool) -> None:
        with self._lock:
            self._db_connected = bool(connected)

    def record_reconnect(self) -> None:
        with self._lock:
            self._db_reconnects += 1

    def record_recoveries(self, count: int) -> None:
        if count <= 0:
            return
        with self._lock:
            self._recoveries += int(count)

    def mark_poll(self, timestamp: float | None = None) -> None:
        now = time.time() if timestamp is None else float(timestamp)
        with self._lock:
            self._last_poll_ts = max(self._last_poll_ts, now)

    def record_job(self, *, kind: str, outcome: str, duration_seconds: float) -> None:
        kind_label = _norm_token(kind)
        outcome_label = _norm_outcome(outcome)
        duration = max(0.0, float(duration_seconds)) if isfinite(duration_seconds) else 0.0
        with self._lock:
            key = (kind_label, outcome_label)
            self._jobs[key] = self._jobs.get(key, 0) + 1
            counts = self._duration_buckets.get(kind_label)
            if counts is None:
                counts = [0] * (len(self._buckets) + 1)
                self._duration_buckets[kind_label] = counts
            for idx, upper in enumerate(self._buckets):
                if duration <= upper:
                    counts[idx] += 1
            counts[-1] += 1
            self._duration_sums[kind_label] = self._duration_sums.get(kind_label, 0.0) + duration
            self._duration_counts[kind_label] = self._duration_counts.get(kind_label, 0) + 1

    def render(
        self,
        *,
        health: QueueHealth | None = None,
        telemetry: OperationalTelemetry | None = None,
    ) -> str:
        """Render worker process metrics and optional live queue/operational telemetry in Prometheus v0.0.4."""
        with self._lock:
            jobs = dict(self._jobs)
            dur_buckets = {k: list(v) for k, v in self._duration_buckets.items()}
            dur_sums = dict(self._duration_sums)
            dur_counts = dict(self._duration_counts)
            inflight = self._inflight
            concurrency_limit = self._concurrency_limit
            db_connected = self._db_connected
            db_reconnects = self._db_reconnects
            recoveries = self._recoveries
            last_poll_ts = self._last_poll_ts

        lines: list[str] = []

        lines.append("# HELP cme_worker_jobs_total Total slow-lane jobs processed by kind and outcome.")
        lines.append("# TYPE cme_worker_jobs_total counter")
        for (kind, outcome), value in sorted(jobs.items()):
            labels = _format_labels(WORKER_METRIC_LABELS["cme_worker_jobs_total"], (kind, outcome))
            lines.append(f"cme_worker_jobs_total{labels} {value}")

        lines.append("# HELP cme_worker_job_duration_seconds Slow-lane job execution duration in seconds.")
        lines.append("# TYPE cme_worker_job_duration_seconds histogram")
        for kind in sorted(dur_counts):
            buckets = dur_buckets[kind]
            for idx, upper in enumerate(self._buckets):
                labels = _format_labels(
                    WORKER_METRIC_LABELS["cme_worker_job_duration_seconds"], (kind,), ("le", f"{upper:g}")
                )
                lines.append(f"cme_worker_job_duration_seconds_bucket{labels} {buckets[idx]}")
            inf_labels = _format_labels(
                WORKER_METRIC_LABELS["cme_worker_job_duration_seconds"], (kind,), ("le", "+Inf")
            )
            lines.append(f"cme_worker_job_duration_seconds_bucket{inf_labels} {buckets[-1]}")
            base_labels = _format_labels(WORKER_METRIC_LABELS["cme_worker_job_duration_seconds"], (kind,))
            lines.append(f"cme_worker_job_duration_seconds_sum{base_labels} {dur_sums[kind]:.6f}")
            lines.append(f"cme_worker_job_duration_seconds_count{base_labels} {dur_counts[kind]}")

        lines.append("# HELP cme_worker_inflight_jobs Current number of slow-lane jobs executing concurrently.")
        lines.append("# TYPE cme_worker_inflight_jobs gauge")
        lines.append(f"cme_worker_inflight_jobs {inflight}")

        lines.append("# HELP cme_worker_concurrency_limit Configured maximum concurrent tenant jobs.")
        lines.append("# TYPE cme_worker_concurrency_limit gauge")
        lines.append(f"cme_worker_concurrency_limit {concurrency_limit}")

        lines.append("# HELP cme_worker_db_connected 1 when the worker database pool is connected, else 0.")
        lines.append("# TYPE cme_worker_db_connected gauge")
        lines.append(f"cme_worker_db_connected {1 if db_connected else 0}")

        lines.append("# HELP cme_worker_db_reconnects_total Total database reconnect attempts after connection loss.")
        lines.append("# TYPE cme_worker_db_reconnects_total counter")
        lines.append(f"cme_worker_db_reconnects_total {db_reconnects}")

        lines.append("# HELP cme_worker_recoveries_total Total expired slow-lane leases recovered.")
        lines.append("# TYPE cme_worker_recoveries_total counter")
        lines.append(f"cme_worker_recoveries_total {recoveries}")

        lines.append("# HELP cme_worker_last_poll_timestamp_seconds Unix timestamp of the last completed poll cycle.")
        lines.append("# TYPE cme_worker_last_poll_timestamp_seconds gauge")
        lines.append(f"cme_worker_last_poll_timestamp_seconds {last_poll_ts:.6f}")

        if health is not None:
            lines.append("# HELP cme_worker_queue_due Current due slow-lane jobs across configured tenants.")
            lines.append("# TYPE cme_worker_queue_due gauge")
            lines.append(f"cme_worker_queue_due {health.due}")
            lines.append("# HELP cme_worker_queue_stale_leases Expired running leases across configured tenants.")
            lines.append("# TYPE cme_worker_queue_stale_leases gauge")
            lines.append(f"cme_worker_queue_stale_leases {health.stale_leases}")
            lines.append("# HELP cme_worker_queue_oldest_due_seconds Age in seconds of the oldest due slow-lane job.")
            lines.append("# TYPE cme_worker_queue_oldest_due_seconds gauge")
            lines.append(f"cme_worker_queue_oldest_due_seconds {max(0.0, health.oldest_due_seconds):.6f}")

        queue_counts: Mapping[tuple[str, str], int] | None = telemetry.queue_counts if telemetry is not None else None
        lines.append("# HELP cme_queue_metrics_available 1 when the queue families below were measured, else 0.")
        lines.append("# TYPE cme_queue_metrics_available gauge")
        lines.append(f"cme_queue_metrics_available {0 if queue_counts is None else 1}")
        if queue_counts is not None:
            sanitized = {(_norm_token(k), _norm_token(s)): max(0, int(c)) for (k, s), c in queue_counts.items()}
            lines.append("# HELP cme_queue_depth Current number of jobs in the slow-lane queue by kind and status.")
            lines.append("# TYPE cme_queue_depth gauge")
            for (kind, status), value in sorted(sanitized.items()):
                labels = _format_labels(("kind", "status"), (kind, status))
                lines.append(f"cme_queue_depth{labels} {value}")
            total_jobs = sum(sanitized.values())
            dead_letters = sum(count for (_, status), count in sanitized.items() if status == "dead_letter")
            ratio = (dead_letters / total_jobs) if total_jobs > 0 else 0.0
            lines.append("# HELP cme_queue_dead_letters_total Total number of dead-lettered slow-lane jobs.")
            lines.append("# TYPE cme_queue_dead_letters_total counter")
            lines.append(f"cme_queue_dead_letters_total {dead_letters}")
            lines.append("# HELP cme_queue_dead_letter_ratio Fraction of slow-lane jobs in dead_letter state.")
            lines.append("# TYPE cme_queue_dead_letter_ratio gauge")
            lines.append(f"cme_queue_dead_letter_ratio {ratio:.6f}")

        return "\n".join(lines) + "\n"


def create_worker_app(
    pool: AsyncConnectionPool,
    settings: WorkerSettings,
    metrics: WorkerMetrics,
) -> Any:
    """Build the unauthenticated, content-free Starlette app serving worker ``/healthz`` and ``/metrics``."""
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route

    async def healthz(_request: Request) -> Response:
        try:
            async with pool.connection(timeout=2.0) as connection:
                await connection.execute("SELECT 1")
                async with connection.transaction():
                    await connection.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(settings.role)))
                    reconciled = await is_reconciled(connection, schema_name=settings.schema)
                if not reconciled:
                    return JSONResponse(
                        {"status": "unavailable", "reason": "restore_not_reconciled"},
                        status_code=503,
                    )
                health = await queue_health(
                    connection,
                    users=settings.users,
                    schema_name=settings.schema,
                    role=settings.role,
                )
        except Exception as error:  # noqa: BLE001 - health probe reports status only
            metrics.set_db_connected(False)
            logger.warning("worker_healthz_failed", error_type=type(error).__name__)
            return JSONResponse({"status": "unavailable", "reason": "database_unavailable"}, status_code=503)

        metrics.set_db_connected(True)
        if health.verdict == "unhealthy":
            return JSONResponse(
                {
                    "status": "unavailable",
                    "verdict": health.verdict,
                    "due": health.due,
                    "stale_leases": health.stale_leases,
                },
                status_code=503,
            )
        status_label = "ok" if health.verdict == "healthy" else "degraded"
        return JSONResponse(
            {
                "status": status_label,
                "verdict": health.verdict,
                "due": health.due,
                "stale_leases": health.stale_leases,
            },
            status_code=200,
        )

    async def metrics_endpoint(_request: Request) -> Response:
        health: QueueHealth | None = None
        telemetry: OperationalTelemetry | None = None
        try:
            async with pool.connection(timeout=2.0) as connection:
                health = await queue_health(
                    connection,
                    users=settings.users,
                    schema_name=settings.schema,
                    role=settings.role,
                )
                telemetry = await read_operational_telemetry(
                    connection,
                    schema_name=settings.schema,
                    role=settings.role,
                )
            metrics.set_db_connected(True)
        except Exception as error:  # noqa: BLE001 - metrics scrape degrades gracefully
            metrics.set_db_connected(False)
            logger.warning("worker_metrics_scrape_failed", error_type=type(error).__name__)

        payload = metrics.render(health=health, telemetry=telemetry)
        return Response(payload, media_type=PROMETHEUS_CONTENT_TYPE)

    return Starlette(
        routes=[
            Route("/healthz", healthz, methods=["GET"]),
            Route("/metrics", metrics_endpoint, methods=["GET"]),
        ]
    )


__all__ = [
    "WORKER_METRIC_LABELS",
    "WorkerMetrics",
    "create_worker_app",
]

"""Least-privilege aggregate operational telemetry without ``BYPASSRLS`` (``V2-D144``, ``T-45``, ``T-48``).

Reads content-free, tenant-free aggregates from the migration-41 tables (``queue_metrics_aggregate``,
``erasure_journal_status``, ``maintenance_status``) under ``SET LOCAL ROLE <runtime_role>``. Each table grants
``SELECT`` only to the restricted runtime role and holds zero tenant identifiers or memory content, so neither the
HTTP host nor the worker needs ``BYPASSRLS`` to expose queue depth, dead-letter ratio, erasure-journal lag, or
maintenance health.
"""

from __future__ import annotations

from dataclasses import dataclass

import structlog
from psycopg import AsyncConnection, sql
from psycopg.errors import InsufficientPrivilege, UndefinedTable
from psycopg.rows import tuple_row

logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class JournalTelemetry:
    """Content-free erasure-journal export lag snapshot (``T-48``)."""

    completed_deletions: int = 0
    exported_deletions: int = 0
    unexported_deletions: int = 0
    lag_seconds: float = 0.0
    last_export_timestamp_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class MaintenanceTelemetry:
    """Content-free maintenance scheduler health snapshot (``V2-D119``)."""

    status: str = "never_run"
    last_run_timestamp_seconds: float = 0.0
    last_success_timestamp_seconds: float = 0.0
    duration_seconds: float = 0.0
    tenants_total: int = 0
    failed_tenants: int = 0
    runs_total: int = 0
    failures_total: int = 0

    @property
    def healthy(self) -> int:
        return 1 if self.status == "ok" else 0


@dataclass(frozen=True, slots=True)
class OperationalTelemetry:
    """Combined aggregate snapshot; each section is ``None`` when unmeasured (never a false zero)."""

    queue_counts: dict[tuple[str, str], int] | None = None
    journal: JournalTelemetry | None = None
    maintenance: MaintenanceTelemetry | None = None


async def read_operational_telemetry(
    connection: AsyncConnection,
    *,
    schema_name: str = "cme_engine",
    role: str | None = None,
) -> OperationalTelemetry:
    """Read deployment-wide aggregate telemetry under ``role`` (no ``BYPASSRLS`` required).

    Each section executes inside its own savepoint so an individual missing grant or unapplied table degrades only
    that section to ``None`` rather than hiding the remaining metrics or fabricating zeros.
    """
    queue_counts: dict[tuple[str, str], int] | None = None
    journal: JournalTelemetry | None = None
    maintenance: MaintenanceTelemetry | None = None

    async with connection.transaction():
        if role:
            await connection.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))

        try:
            async with connection.transaction():
                async with connection.cursor(row_factory=tuple_row) as cursor:
                    await cursor.execute(
                        sql.SQL(
                            "SELECT kind, status, sum(job_count) FROM {t} "
                            "GROUP BY kind, status HAVING sum(job_count) > 0"
                        ).format(t=sql.Identifier(schema_name, "queue_metrics_aggregate"))
                    )
                    rows = await cursor.fetchall()
            queue_counts = {(str(kind), str(status)): int(total) for kind, status, total in rows}
        except (InsufficientPrivilege, UndefinedTable) as error:
            logger.warning("telemetry_queue_read_unavailable", error_type=type(error).__name__)

        try:
            async with connection.transaction():
                async with connection.cursor(row_factory=tuple_row) as cursor:
                    await cursor.execute(
                        sql.SQL(
                            "SELECT completed_deletions, exported_deletions,"
                            " COALESCE(EXTRACT(EPOCH FROM last_exported_at), 0)::float,"
                            " CASE"
                            "   WHEN completed_deletions <= exported_deletions THEN 0.0::float"
                            "   ELSE GREATEST(0.0, EXTRACT(EPOCH FROM ("
                            "     statement_timestamp()"
                            "     - COALESCE(oldest_unexported_at, last_exported_at, latest_deletion_at)"
                            "   )))::float"
                            " END"
                            " FROM {t} WHERE id = 1"
                        ).format(t=sql.Identifier(schema_name, "erasure_journal_status"))
                    )
                    j_row = await cursor.fetchone()
            if j_row is None:
                journal = JournalTelemetry()
            else:
                completed = max(0, int(j_row[0]))
                exported = max(0, int(j_row[1]))
                journal = JournalTelemetry(
                    completed_deletions=completed,
                    exported_deletions=exported,
                    unexported_deletions=max(0, completed - exported),
                    last_export_timestamp_seconds=max(0.0, float(j_row[2])),
                    lag_seconds=max(0.0, float(j_row[3])),
                )
        except (InsufficientPrivilege, UndefinedTable) as error:
            logger.warning("telemetry_journal_read_unavailable", error_type=type(error).__name__)

        try:
            async with connection.transaction():
                async with connection.cursor(row_factory=tuple_row) as cursor:
                    await cursor.execute(
                        sql.SQL(
                            "SELECT status,"
                            " COALESCE(EXTRACT(EPOCH FROM last_run_at), 0)::float,"
                            " COALESCE(EXTRACT(EPOCH FROM last_success_at), 0)::float,"
                            " duration_seconds::float,"
                            " tenants_total, failed_tenants, runs_total, failures_total"
                            " FROM {t} WHERE id = 1"
                        ).format(t=sql.Identifier(schema_name, "maintenance_status"))
                    )
                    m_row = await cursor.fetchone()
            if m_row is None:
                maintenance = MaintenanceTelemetry()
            else:
                maintenance = MaintenanceTelemetry(
                    status=str(m_row[0]),
                    last_run_timestamp_seconds=max(0.0, float(m_row[1])),
                    last_success_timestamp_seconds=max(0.0, float(m_row[2])),
                    duration_seconds=max(0.0, float(m_row[3])),
                    tenants_total=max(0, int(m_row[4])),
                    failed_tenants=max(0, int(m_row[5])),
                    runs_total=max(0, int(m_row[6])),
                    failures_total=max(0, int(m_row[7])),
                )
        except (InsufficientPrivilege, UndefinedTable) as error:
            logger.warning("telemetry_maintenance_read_unavailable", error_type=type(error).__name__)

    return OperationalTelemetry(queue_counts=queue_counts, journal=journal, maintenance=maintenance)


__all__ = [
    "JournalTelemetry",
    "MaintenanceTelemetry",
    "OperationalTelemetry",
    "read_operational_telemetry",
]

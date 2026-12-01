"""Bounded cognition cost events and the durable report query (C-027, #328).

The ledger deliberately stores one provider attempt per row. Its fields are bounded and content-free, so a report can
aggregate model work without retaining prompts, completions, secrets or latent labels. Callers own the transaction and
must invoke these methods through the tenant-scoped runtime connection.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row

Outcome = Literal["success", "failure"]


class AccountingError(ValueError):
    """Static validation code without content or identifiers."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _text(value: object, code: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
        raise AccountingError(code)
    return value


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise AccountingError("token_count_invalid")
    return value


@dataclass(frozen=True, slots=True)
class CostEvent:
    """One bounded provider attempt. ``idempotency_key`` makes retries safe to replay."""

    operation_id: str
    idempotency_key: str
    operation: str
    provider: str
    model: str
    configuration_id: str
    attempt: int
    outcome: Outcome
    input_tokens: int = 0
    output_tokens: int = 0
    embedding_tokens: int = 0
    latency_ms: Decimal = Decimal(0)
    cost_usd: Decimal = Decimal(0)
    provenance_ref: str | None = None

    def __post_init__(self) -> None:
        for value, code, maximum in (
            (self.operation_id, "operation_id_invalid", 192),
            (self.idempotency_key, "idempotency_key_invalid", 192),
            (self.operation, "operation_invalid", 96),
            (self.provider, "provider_invalid", 96),
            (self.model, "model_invalid", 192),
            (self.configuration_id, "configuration_id_invalid", 192),
        ):
            _text(value, code, maximum)
        if isinstance(self.attempt, bool) or not isinstance(self.attempt, int) or not 0 < self.attempt <= 1000:
            raise AccountingError("attempt_invalid")
        if self.outcome not in ("success", "failure"):
            raise AccountingError("outcome_invalid")
        for value in (self.input_tokens, self.output_tokens, self.embedding_tokens):
            _count(value)
        if not isinstance(self.latency_ms, Decimal) or not self.latency_ms.is_finite() or self.latency_ms < 0:
            raise AccountingError("latency_invalid")
        if not isinstance(self.cost_usd, Decimal) or not self.cost_usd.is_finite() or self.cost_usd < 0:
            raise AccountingError("cost_invalid")
        if self.provenance_ref is not None:
            _text(self.provenance_ref, "provenance_ref_invalid", 192)


@dataclass(frozen=True, slots=True)
class CostDimension:
    operation: str
    provider: str
    model: str
    configuration_id: str
    events: int
    successes: int
    failures: int
    input_tokens: int
    output_tokens: int
    embedding_tokens: int
    latency_ms: Decimal
    cost_usd: Decimal


@dataclass(frozen=True, slots=True)
class CostLedgerReport:
    """Tenant-scoped aggregation over the requested durable accounting window."""

    window_start: datetime
    window_end: datetime
    event_count: int
    successes: int
    failures: int
    input_tokens: int
    output_tokens: int
    embedding_tokens: int
    latency_ms: Decimal
    cost_usd: Decimal
    dimensions: tuple[CostDimension, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "window_start": self.window_start.isoformat(),
            "window_end": self.window_end.isoformat(),
            "event_count": self.event_count,
            "successes": self.successes,
            "failures": self.failures,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "embedding_tokens": self.embedding_tokens,
            "latency_ms": str(self.latency_ms),
            "cost_usd": str(self.cost_usd),
            "dimensions": [
                {
                    "operation": item.operation,
                    "provider": item.provider,
                    "model": item.model,
                    "configuration_id": item.configuration_id,
                    "events": item.events,
                    "successes": item.successes,
                    "failures": item.failures,
                    "input_tokens": item.input_tokens,
                    "output_tokens": item.output_tokens,
                    "embedding_tokens": item.embedding_tokens,
                    "latency_ms": str(item.latency_ms),
                    "cost_usd": str(item.cost_usd),
                }
                for item in self.dimensions
            ],
        }


class CostLedger:
    """Persistence adapter for content-free cost events."""

    def __init__(self, connection: AsyncConnection, *, schema_name: str = "cme_engine") -> None:
        self.connection = connection
        self.schema_name = schema_name
        self.table = sql.Identifier(schema_name, "cost_event")

    async def record(self, user_id: str, event: CostEvent) -> bool:
        """Insert an event once and return whether this call created the row."""
        if not isinstance(user_id, str) or not user_id.strip():
            raise AccountingError("user_id_invalid")
        event_id = f"ce_{uuid4().hex}"
        async with self.connection.cursor() as cursor:
            await cursor.execute(
                sql.SQL(
                    "INSERT INTO {} (id, user_id, operation_id, idempotency_key, operation, provider, model, "
                    "configuration_id, attempt, outcome, input_tokens, output_tokens, embedding_tokens, latency_ms, "
                    "cost_usd, provenance_ref) VALUES "
                    "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (user_id, operation_id, idempotency_key) DO NOTHING"
                ).format(self.table),
                (
                    event_id,
                    user_id,
                    event.operation_id,
                    event.idempotency_key,
                    event.operation,
                    event.provider,
                    event.model,
                    event.configuration_id,
                    event.attempt,
                    event.outcome,
                    event.input_tokens,
                    event.output_tokens,
                    event.embedding_tokens,
                    event.latency_ms,
                    event.cost_usd,
                    event.provenance_ref,
                ),
            )
        return cursor.rowcount == 1

    async def report(
        self, user_id: str, *, window: timedelta | Mapping[str, object] | None = None
    ) -> CostLedgerReport:
        if window is None:
            start = datetime.now(UTC) - timedelta(hours=1)
            end = datetime.now(UTC)
        elif isinstance(window, timedelta) and window > timedelta(0):
            end = datetime.now(UTC)
            start = end - window
        elif isinstance(window, Mapping) and set(window) == {"start", "end"}:
            start, end = window["start"], window["end"]
            if (
                not isinstance(start, datetime)
                or not isinstance(end, datetime)
                or start.tzinfo is None
                or end.tzinfo is None
            ):
                raise AccountingError("window_invalid")
            start, end = start.astimezone(UTC), end.astimezone(UTC)
        else:
            raise AccountingError("window_invalid")
        if start >= end:
            raise AccountingError("window_invalid")
        async with self.connection.cursor(row_factory=dict_row) as cursor:
            await cursor.execute(
                sql.SQL(
                    "SELECT operation, provider, model, configuration_id, count(*) AS events, "
                    "count(*) FILTER (WHERE outcome = 'success') AS successes, "
                    "count(*) FILTER (WHERE outcome = 'failure') AS failures, sum(input_tokens) AS input_tokens, "
                    "sum(output_tokens) AS output_tokens, sum(embedding_tokens) AS embedding_tokens, "
                    "sum(latency_ms) AS latency_ms, sum(cost_usd) AS cost_usd "
                    "FROM {} WHERE user_id = %s AND recorded_at >= %s AND recorded_at <= %s "
                    "GROUP BY operation, provider, model, configuration_id "
                    "ORDER BY operation, provider, model, configuration_id"
                ).format(self.table),
                (user_id, start, end),
            )
            rows = await cursor.fetchall()
        dimensions = tuple(CostDimension(**{key: row[key] for key in row}) for row in rows)
        return CostLedgerReport(
            window_start=start,
            window_end=end,
            event_count=sum(item.events for item in dimensions),
            successes=sum(item.successes for item in dimensions),
            failures=sum(item.failures for item in dimensions),
            input_tokens=sum(item.input_tokens or 0 for item in dimensions),
            output_tokens=sum(item.output_tokens or 0 for item in dimensions),
            embedding_tokens=sum(item.embedding_tokens or 0 for item in dimensions),
            latency_ms=sum((item.latency_ms or Decimal(0) for item in dimensions), Decimal(0)),
            cost_usd=sum((item.cost_usd or Decimal(0) for item in dimensions), Decimal(0)),
            dimensions=dimensions,
        )


__all__ = ["AccountingError", "CostDimension", "CostEvent", "CostLedger", "CostLedgerReport"]

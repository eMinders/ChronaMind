"""Caller-scoped cognition attempt accounting for online execution and development replay."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import Literal

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row, tuple_row

RETENTION = timedelta(days=30)
CAPACITY = 4096
PUBLIC_OPERATIONS = frozenset({"infer_facet", "propose", "verify", "render", "refute", "schedule"})


class AccountingError(ValueError):
    """A static accounting error code."""


def _digest(value: str) -> bytes:
    if not isinstance(value, str) or not 0 < len(value) <= 192 or not value.strip():
        raise AccountingError("identifier_invalid")
    return sha256(value.encode()).digest()


@dataclass(frozen=True, slots=True)
class CostEvent:
    """Use the committed version ID for an effect. Missing provider counters stay unknown."""

    operation_id: str
    idempotency_key: str
    operation: str
    provider: str
    model: str
    configuration_id: str
    attempt: int
    outcome: Literal["success", "failure"]
    input_tokens: int | None = None
    output_tokens: int | None = None
    embedding_tokens: int | None = None
    latency_ms: Decimal = Decimal(0)
    cost_usd: Decimal | None = None
    provenance_ref: str | None = None
    profile: str = "unspecified"

    def __post_init__(self) -> None:
        if not isinstance(self.operation, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", self.operation):
            raise AccountingError("operation_invalid")
        for value in (
            self.operation_id,
            self.idempotency_key,
            self.profile,
            self.provider,
            self.model,
            self.configuration_id,
        ):
            _digest(value)
        if type(self.attempt) is not int or not 1 <= self.attempt <= 1000:
            raise AccountingError("attempt_invalid")
        if self.outcome not in ("success", "failure") or (
            self.provenance_ref is not None and self.outcome != "success"
        ):
            raise AccountingError("outcome_invalid")
        for value in (self.input_tokens, self.output_tokens, self.embedding_tokens):
            if value is not None and (type(value) is not int or not 0 <= value < 2**63):
                raise AccountingError("token_count_invalid")
        if (
            not isinstance(self.latency_ms, Decimal)
            or not self.latency_ms.is_finite()
            or not 0 <= self.latency_ms <= 10**9
        ):
            raise AccountingError("latency_invalid")
        if self.cost_usd is not None and (
            not isinstance(self.cost_usd, Decimal) or not self.cost_usd.is_finite() or not 0 <= self.cost_usd < 10**12
        ):
            raise AccountingError("cost_invalid")


@dataclass(frozen=True, slots=True)
class CostDimension:
    """Known usage totals and counts of incomplete measurements for a single G6 group."""

    operation: str
    profile: str
    provider: str
    model: str
    configuration_id: str
    outcome: str
    events: int
    effects: int
    retries: int
    unknown_usage: int
    input_tokens: int
    output_tokens: int
    embedding_tokens: int
    latency_ms: Decimal
    cost_usd: Decimal


@dataclass(frozen=True, slots=True)
class CostLedgerReport:
    """The retained attempts, grouped by their deployment identifiers and outcome."""

    window_start: datetime
    window_end: datetime
    dimensions: tuple[CostDimension, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "window_start": self.window_start.isoformat(),
            "window_end": self.window_end.isoformat(),
            "event_count": sum(row.events for row in self.dimensions),
            "effects": sum(row.effects for row in self.dimensions),
            "dimensions": [
                asdict(row) | {"latency_ms": str(row.latency_ms), "cost_usd": str(row.cost_usd)}
                for row in self.dimensions
            ],
        }


class CostLedger:
    """Use within the authenticated principal's Runtime.session. Writes share the effect's transaction."""

    def __init__(self, connection: AsyncConnection, *, schema_name: str = "cme_engine") -> None:
        self.connection = connection
        self.table = sql.Identifier(schema_name, "cost_event")

    async def reserve(
        self,
        user_id: str,
        pending: CostEvent,
        *,
        tokens: int,
        token_cap: int | None,
        usd: Decimal | None,
        usd_cap: Decimal | None,
    ) -> bool:
        """Serialize admission with record(). An unresolved attempt blocks further capped calls.

        At capacity we cannot prove the last 24 hours are complete. Refuse until rows age out.
        The caller commits this transaction before sending anything to the provider.
        """
        async with self.connection.cursor(row_factory=tuple_row) as cursor:
            await cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))", ("cme:cost", user_id))
            worker_configuration = _digest(pending.configuration_id)
            await cursor.execute(
                sql.SQL("""SELECT count(*),
                count(*) FILTER (
                    WHERE configuration_id=%s AND recorded_at >= statement_timestamp() - interval '24 hours'
                ),
                count(*) FILTER (
                    WHERE configuration_id=%s AND recorded_at >= statement_timestamp() - interval '24 hours'
                        AND input_tokens IS NOT NULL AND output_tokens IS NOT NULL
                ),
                coalesce(
                    sum(
                        coalesce(input_tokens::numeric, 0) + coalesce(output_tokens, 0) + coalesce(embedding_tokens, 0)
                    ) FILTER (WHERE recorded_at >= statement_timestamp() - interval '24 hours'), 0
                ),
                count(*) FILTER (
                    WHERE configuration_id=%s AND recorded_at >= statement_timestamp() - interval '24 hours'
                        AND cost_usd IS NOT NULL
                ),
                coalesce(sum(cost_usd) FILTER (
                    WHERE recorded_at >= statement_timestamp() - interval '24 hours'
                ), 0)
                FROM {} WHERE user_id=%s AND recorded_at >= statement_timestamp() - %s""").format(self.table),
                (worker_configuration, worker_configuration, worker_configuration, user_id, RETENTION),
            )
            row = await cursor.fetchone()
            assert row is not None
            retained_count, count, measured, used, priced, spent = row
            # `record()` trims the shared 30-day ledger across all configurations. Refuse at capacity
            # even when the rows filling it are unrelated, or that eviction could erase worker usage
            # still needed for the 24-hour admission window.
            if retained_count >= CAPACITY:
                return False
            if token_cap is not None and (measured != count or used + tokens > token_cap):
                return False
            if usd_cap is not None and (priced != count or usd is None or spent + usd > usd_cap):
                return False
            return await self.record(user_id, pending)

    async def settle(self, user_id: str, event: CostEvent) -> None:
        """Replace the unknown failure atomically under the runtime role's insert/delete grants."""
        await self.connection.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))", ("cme:cost", user_id)
        )
        await self.connection.execute(
            sql.SQL("""DELETE FROM {} WHERE user_id=%s AND operation_id=%s
            AND idempotency_key=%s AND attempt=%s AND outcome='failure' AND input_tokens IS NULL""").format(
                self.table
            ),
            (user_id, _digest(event.operation_id), _digest(event.idempotency_key), event.attempt),
        )
        await self.record(user_id, event)

    async def record(self, user_id: str, event: CostEvent) -> bool:
        """Record once within the retention horizon. Serialize competing writers for the same principal."""
        async with self.connection.transaction():
            await self.connection.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))", ("cme:cost", user_id)
            )
            await self.connection.execute(
                sql.SQL("DELETE FROM {} WHERE user_id = %s AND recorded_at < statement_timestamp() - %s").format(
                    self.table
                ),
                (user_id, RETENTION),
            )
            params = (
                user_id,
                event.operation if event.operation in PUBLIC_OPERATIONS else _digest(event.operation).hex(),
                _digest(event.operation_id),
                _digest(event.idempotency_key),
                _digest(event.profile),
                _digest(event.provider),
                _digest(event.model),
                _digest(event.configuration_id),
                event.attempt,
                event.outcome,
                event.input_tokens,
                event.output_tokens,
                event.embedding_tokens,
                event.latency_ms,
                event.cost_usd,
                event.provenance_ref,
            )
            inserted = await self.connection.execute(
                sql.SQL("""INSERT INTO {} (user_id, operation, operation_id,
                idempotency_key, profile, provider, model, configuration_id, attempt, outcome,
                input_tokens, output_tokens, embedding_tokens, latency_ms, cost_usd, provenance_ref) VALUES
                (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""").format(self.table),
                params,
            )
            await self.connection.execute(
                sql.SQL("""DELETE FROM {t} WHERE user_id = %s AND
                ctid IN (SELECT ctid FROM {t} WHERE user_id = %s
                    ORDER BY recorded_at DESC, ctid DESC OFFSET %s)""").format(t=self.table),
                (user_id, user_id, CAPACITY),
            )
            return inserted.rowcount == 1

    async def report(self, user_id: str, *, start: datetime, end: datetime) -> CostLedgerReport:
        """Count a produced version once across attempts and groups in the requested window."""
        async with self.connection.cursor(row_factory=dict_row) as cursor:
            await cursor.execute(
                sql.SQL("""WITH retained AS (
                SELECT *,row_number() OVER (PARTITION BY provenance_ref ORDER BY recorded_at, operation, operation_id,
                    idempotency_key, attempt) AS effect_number FROM {} WHERE user_id = %s
                    AND recorded_at >= statement_timestamp() - %s)
                SELECT operation, encode(profile,'hex') AS profile, encode(provider,'hex') AS provider,
                encode(model,'hex') AS model, encode(configuration_id,'hex') AS configuration_id, outcome,
                count(*) AS events, count(*) FILTER (WHERE provenance_ref IS NOT NULL AND effect_number=1) AS effects,
                count(*) FILTER (WHERE attempt > 1) AS retries, count(*) FILTER (WHERE input_tokens IS NULL OR
                output_tokens IS NULL OR embedding_tokens IS NULL OR cost_usd IS NULL) AS unknown_usage,
                coalesce(sum(input_tokens),0) AS input_tokens, coalesce(sum(output_tokens),0) AS output_tokens,
                coalesce(sum(embedding_tokens),0) AS embedding_tokens, sum(latency_ms) AS latency_ms,
                coalesce(sum(cost_usd),0) AS cost_usd FROM retained WHERE recorded_at BETWEEN %s AND %s
                GROUP BY 1,2,3,4,5,6 ORDER BY 1,2,3,4,5,6""").format(self.table),
                (user_id, RETENTION, start, end),
            )
            rows = await cursor.fetchall()
        for row in rows:
            for field in ("input_tokens", "output_tokens", "embedding_tokens"):
                row[field] = int(row[field])
        return CostLedgerReport(start, end, tuple(CostDimension(**row) for row in rows))

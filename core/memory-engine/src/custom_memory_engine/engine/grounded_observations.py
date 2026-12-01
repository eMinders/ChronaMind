"""Grounded observations backed by distinct user turns in the caller's scope."""

from collections.abc import Sequence

from psycopg import AsyncConnection, sql
from psycopg.rows import tuple_row

from custom_memory_engine.engine.abstraction_ledger import LedgerError


async def grounded_observations(
    connection: AsyncConnection, user_id: str, sources: Sequence[str], *, scope_path: str, schema_name: str
) -> list[tuple[str, str, str]]:
    """Read each current artifact and its one user-authored turn; reject missing or shared witnesses."""
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL("""
            SELECT v.id, v.content, t.id, t.content, t.role
            FROM {versions} AS v JOIN {evidence} AS e ON (v.user_id, v.id) = (e.user_id, e.version_id)
            LEFT JOIN {turns} AS t ON (t.user_id, t.id) = (e.user_id, e.turn_id)
            WHERE v.user_id = %s AND v.scope_path = %s AND v.id = ANY(%s)
              AND v.kind IN ('episode','claim') AND v.lifecycle IN ('observed','asserted')
              AND v.event_range @> {clock}() AND v.recorded_range @> {clock}()
              AND v.status = 'active' AND v.assertion_mode = 'asserted'
            ORDER BY v.id
        """).format(
                versions=sql.Identifier(schema_name, "memory_version"),
                evidence=sql.Identifier(schema_name, "memory_evidence"),
                turns=sql.Identifier(schema_name, "turn"),
                clock=sql.Identifier(schema_name, "clock_now"),
            ),
            (user_id, scope_path, list(sources)),
        )
        rows = await cursor.fetchall()
    if (
        len(rows) != len(sources)
        or {row[0] for row in rows} != set(sources)
        or len({row[2] for row in rows}) != len(rows)
    ):
        raise LedgerError("insufficient_evidence")
    if any(
        role != "user" or turn_id is None or not isinstance(turn_content, str)
        for _, _, turn_id, turn_content, role in rows
    ):
        raise LedgerError("insufficient_evidence")
    return [(identifier, content, turn_content) for identifier, content, _, turn_content, _ in rows]

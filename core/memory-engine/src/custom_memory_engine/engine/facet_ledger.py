"""Tier-A grounding for the bounded UM-010 operator, inside infer's runtime transaction."""

from collections.abc import Sequence

from psycopg import AsyncConnection, sql
from psycopg.rows import tuple_row

from custom_memory_engine.api.facet_predicate import FacetPredicate, read_observation
from custom_memory_engine.engine.abstraction_ledger import DerivedLedger, LedgerError, derive_ledger
from custom_memory_engine.scope.access import ReadSet


async def derive_facet_ledger(
    connection: AsyncConnection,
    user_id: str,
    sources: Sequence[str],
    *,
    predicate: FacetPredicate,
    scope_path: str,
    read_set: ReadSet,
    schema_name: str = "cme_engine",
) -> DerivedLedger:
    """Count distinct, current, same-scope observations of the proposed predicate.

    A readable version is insufficient by itself: the authenticated user's actual turn
    must independently express the same choice. Two versions of one turn are one
    witness. Ambiguous provenance fails closed. The general ledger retains its grounded
    contradiction checks, and its extra lineage must be recorded by the caller.
    """
    if not 2 <= len(sources) <= 256 or len(set(sources)) != len(sources):
        raise LedgerError("insufficient_evidence")
    general = await derive_ledger(
        connection,
        user_id,
        sources,
        statement=predicate.statement,
        scope_path=scope_path,
        read_set=read_set,
        schema_name=schema_name,
    )
    visible = set(general.support_ids + general.counter_ids + general.undetermined_ids)
    if visible != set(sources):
        raise LedgerError("insufficient_evidence")
    # A contradiction whose other endpoint is outside the bounded window cannot be
    # silently omitted from the closure, or included across the source scope.
    if set(general.derivation_sources) != visible:
        raise LedgerError("contradictory_derivation")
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
    if len(rows) != len(sources) or {row[0] for row in rows} != visible or len({row[2] for row in rows}) != len(rows):
        raise LedgerError("insufficient_evidence")
    support, counter, undetermined = [], [], []
    for identifier, content, turn_id, turn_content, role in rows:
        if role != "user" or turn_id is None:
            raise LedgerError("insufficient_evidence")
        observed = read_observation(identifier, scope_path, content)
        if (
            observed is None
            or observed.slot != predicate.slot
            or read_observation(identifier, scope_path, turn_content) != observed
        ):
            raise LedgerError("facet_source_mismatch")
        if identifier in general.undetermined_ids or observed.value is None:
            undetermined.append(identifier)
        elif identifier in general.counter_ids or observed.value != predicate.value:
            counter.append(identifier)
        else:
            support.append(identifier)
    if len(support) < 2 or len(support) * 2 <= len(rows):
        raise LedgerError("insufficient_evidence")
    return DerivedLedger(
        len(support),
        len(counter),
        len(undetermined),
        len(rows),
        tuple(support),
        tuple(counter),
        tuple(undetermined),
        general.derivation_sources,
    )

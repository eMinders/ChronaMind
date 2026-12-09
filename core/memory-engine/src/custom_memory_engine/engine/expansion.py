"""The association stage of retrieval."""

from collections.abc import Sequence
from datetime import datetime

from psycopg import AsyncConnection, sql
from psycopg.rows import tuple_row

from custom_memory_engine.engine.predicates import ScopedRow, TemporalQuery, compile_predicate, scoped_artifact_filter
from custom_memory_engine.scope.access import ReadSet, read_predicate_named

# Migration 3 caps degree at 32. One hop bounds incident edges per seed at 32, versus up to 1,024
# additional inspections at two hops. This is a performance default, ahead of E-036's G3 measurement.
# ``engine.planning.DEFAULT_HOP_BUDGET`` restates it (that module may not import this one); a test pins them together.
DEFAULT_HOP_BUDGET = 1


async def expand_associations(
    connection: AsyncConnection,
    query: TemporalQuery,
    read_set: ReadSet,
    seed_ids: Sequence[str],
    *,
    database_clock: datetime,
    hop_budget: int = DEFAULT_HOP_BUDGET,
    row_budget: int,
    schema_name: str = "cme_engine",
) -> tuple[ScopedRow, ...]:
    """Return non-seed artifacts in minimum-hop order, breaking ties by artifact ID.

    Follow ``related_to``, ``contradicts`` and ``instance_of`` both ways and ``precedes`` from successor
    to predecessor. Follow the stored direction for ``refines``, ``specialises``, ``caused_by``, ``part_of``,
    ``corroborated_by`` and ``supersedes``. Edge weight does not affect reach or order.

    The hop budget bounds supplemental retrieval. At the boundary, return what was found. A budget of
    zero disables expansion.

    ``row_budget`` bounds the *response* (``E-032-F2``): at most that many reached rows, taken in the returned order,
    so a whole response is bounded whatever the graph's out-degree. It has **no default**, because a forgotten budget
    is precisely the unbounded response the finding describes -- one seed at migration 3's incident cap returned 32
    reached rows for a plan whose ``limit`` was 1, and the one-hop ceiling is 32 x ``MAX_LIMIT``. The executor passes
    the plan's own ``rows``, so a response is at most twice ``limit``: the candidates plus one page of reached rows.
    Truncation follows the order this function already guarantees (nearest hop first, then artifact id), so a
    truncated page is a deterministic prefix and not a silent failure.

    Every seed and reached artifact must pass the temporal and read predicates.
    Each hop also requires an association in the read set. Audit filters artifacts at the requested belief
    time using readable associations from the stored graph.
    """
    if isinstance(hop_budget, bool) or not isinstance(hop_budget, int) or hop_budget < 0:
        raise ValueError("nonnegative_hop_budget_required")
    if isinstance(row_budget, bool) or not isinstance(row_budget, int) or row_budget < 0:
        raise ValueError("nonnegative_row_budget_required")
    if not hop_budget or not seed_ids or read_set.empty or not row_budget:
        return ()

    temporal = compile_predicate(query, alias="m", database_clock=database_clock, cross_tenant=True)
    # Both eligibility CTEs read one table, so the same unqualified selector predicate binds to each table's
    # own scope and visibility. Inlining lets PostgreSQL combine it with the endpoint lookups.
    readable, read_parameters = read_predicate_named(read_set, "scope_path", "visibility")
    statement = sql.SQL(
        """
        WITH RECURSIVE eligible AS NOT MATERIALIZED (
            SELECT m.id
            FROM {versions} AS m
            WHERE {artifact_filter}
        ), readable_associations AS NOT MATERIALIZED (
            SELECT from_id, to_id, type
            FROM {associations}
            WHERE {readable}
        ), reached (id, hop) AS (
            SELECT id, 0::bigint FROM eligible
            WHERE id = ANY(%(seeds)s)
              AND NULLIF(pg_catalog.current_setting('app.user_id', true), '') = %(user_id)s
            UNION
            SELECT m.id, r.hop + 1
            FROM reached AS r
            CROSS JOIN LATERAL (
                SELECT a.to_id AS id FROM readable_associations AS a
                WHERE a.from_id = r.id
                  AND a.type IN ('related_to', 'contradicts', 'instance_of', 'refines',
                                 'specialises', 'caused_by', 'part_of', 'corroborated_by', 'supersedes')
                UNION ALL
                SELECT a.from_id AS id FROM readable_associations AS a
                WHERE a.to_id = r.id
                  AND a.type IN ('related_to', 'contradicts', 'instance_of', 'precedes')
            ) AS endpoint
            JOIN eligible AS m ON m.id = endpoint.id
            WHERE r.hop < %(hop_budget)s
        ), shortest AS (
            SELECT id, min(hop) AS hop FROM reached GROUP BY id HAVING min(hop) > 0
        )
        SELECT m.id, m.kind, m.lifecycle, m.content, m.scope_path, m.visibility, s.hop,
               m.um_facet, m.predicate_key, m.semantic_slot
        FROM shortest AS s JOIN {versions} AS m ON m.id = s.id
        ORDER BY s.hop, m.id
        LIMIT %(row_budget)s
        """
    ).format(
        versions=sql.Identifier(schema_name, "memory_version"),
        associations=sql.Identifier(schema_name, "association"),
        artifact_filter=scoped_artifact_filter(temporal.statement, readable),
        readable=readable,
    )
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            statement,
            {
                **temporal.parameters,
                **read_parameters,
                "seeds": list(seed_ids),
                "hop_budget": hop_budget,
                "row_budget": row_budget,
            },
        )
        return tuple(
            ScopedRow(
                str(id_),
                str(kind),
                str(lifecycle),
                str(content),
                str(scope),
                str(visibility),
                int(hop),
                predicate_key=str(predicate_key or ""),
                semantic_slot=slot,
                um_facet=facet,
            )
            for id_, kind, lifecycle, content, scope, visibility, hop, facet, predicate_key, slot in (
                await cursor.fetchall()
            )
        )

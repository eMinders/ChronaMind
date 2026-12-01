"""Content-free metadata for a notified association, including both endpoints' read checks."""

from dataclasses import dataclass

from psycopg import AsyncConnection, sql
from psycopg.rows import tuple_row

from custom_memory_engine.api.entry import CallerContext, EntryError
from custom_memory_engine.api.runtime import Runtime
from custom_memory_engine.engine.artifact_provenance import read_artifact_provenance
from custom_memory_engine.engine.channels import stale_of
from custom_memory_engine.engine.protected_attributes import contains_protected_attribute
from custom_memory_engine.engine.provenance import MAX_PROVENANCE_DEPTH, provenance_view
from custom_memory_engine.engine.staleness import ClosureCache, staleness_inputs
from custom_memory_engine.scope.access import row_visible


@dataclass(frozen=True, slots=True)
class AssociationStats:
    association_id: str
    evidence_id: str
    target_id: str
    lifecycle: str
    stale: bool
    eligible: bool
    evidence_type: str | None


async def association_stats(
    runtime: Runtime, conn: AsyncConnection, ctx: CallerContext, edge_id: str, *, lock: bool = False
) -> AssociationStats:
    async with conn.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL("""SELECT a.from_id, a.to_id, t.lifecycle, a.scope_path, a.visibility,
                       e.scope_path, e.visibility, t.scope_path, t.visibility,
                       a.type = 'contradicts' AND a.origin IN ('tier_c','grounding_policy')
                       AND e.lifecycle IN ('observed','asserted') AND e.status = 'active'
                       AND COALESCE(e.assertion_mode, 'asserted') = 'asserted' AND t.status = 'active'
                       AND e.event_range @> clock_now() AND t.event_range @> clock_now()
                       AND e.recorded_range @> clock_now() AND t.recorded_range @> clock_now()
                       AND lower(e.recorded_range) >= lower(t.recorded_range)
                       AND (t.lifecycle IN ('observed','asserted') OR
                            (t.lifecycle = 'inferred' AND t.created_by = %s AND t.created_tier = 'B'))
                       AND NOT EXISTS (SELECT 1 FROM {constraints} n WHERE n.user_id = t.user_id
                           AND n.scope_path = t.scope_path AND n.predicate_key = t.predicate_key
                           AND n.lifted_at IS NULL), e.content, t.content, t.predicate_key, e.predicate_key,
                       (SELECT min(me.source_type::text) FROM {evidence_table} me
                        WHERE me.version_id=e.id AND me.user_id=e.user_id)
                       FROM {a} a JOIN {v} e ON (e.user_id,e.id) = (a.user_id,a.from_id)
                       JOIN {v} t ON (t.user_id,t.id) = (a.user_id,a.to_id)
                       WHERE a.user_id = %s AND a.id = %s""").format(
                constraints=runtime.table("negative_constraint"),
                evidence_table=runtime.table("memory_evidence"),
                a=runtime.table("association"),
                v=runtime.table("memory_version"),
            )
            + (sql.SQL(" FOR UPDATE OF a,e,t") if lock else sql.SQL("")),
            (ctx.principal, ctx.principal, edge_id),
        )
        row = await cursor.fetchone()
    if not row or not all(row_visible(ctx.read_set, row[i], row[i + 1]) for i in (3, 5, 7)):
        raise EntryError("forbidden")
    evidence, target = str(row[0]), str(row[1])
    evidence_type = row[14]
    eligible = (
        evidence_type is not None
        and bool(row[9])
        and row[5] == row[7] == ctx.write_scope
        and not contains_protected_attribute(*row[10:14])
    )
    if eligible:
        attribution = await read_artifact_provenance(
            conn,
            user_id=ctx.principal,
            artifact_kind="association",
            artifact_id=edge_id,
            read_set=ctx.read_set,
            provenance_key=runtime.provenance_key,
            schema_name=runtime.schema_name,
        )
        eligible = bool(attribution) and all(
            a.readable
            and a.origin_kind in ("tier_c_call", "evidence_version")
            and (a.source_reference is None or getattr(a.source_reference, "scope_path", None) == ctx.write_scope)
            for a in attribution
        )
    for endpoint in (evidence, target):
        if not eligible:
            break
        lineage = await provenance_view(
            conn,
            ctx.principal,
            endpoint,
            depth=MAX_PROVENANCE_DEPTH,
            read_set=ctx.read_set,
            key=runtime.provenance_key,
            schema_name=runtime.schema_name,
        )
        eligible = (
            bool(lineage.edges)
            and not lineage.depth_limited
            and all(getattr(edge.reference, "scope_path", None) == ctx.write_scope for edge in lineage.edges)
        )
    stale = (
        eligible
        and row[2] == "inferred"
        and stale_of(
            await staleness_inputs(conn, ctx.principal, target, cache=ClosureCache(), schema_name=runtime.schema_name)
        )
    )
    return AssociationStats(edge_id, evidence, target, str(row[2]), stale, eligible, evidence_type)

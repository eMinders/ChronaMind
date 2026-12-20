"""Query-local support for generalization. Never count an inference as its own evidence."""

from collections.abc import Mapping, Sequence
from dataclasses import replace

from psycopg import AsyncConnection, sql
from psycopg.rows import tuple_row

from custom_memory_engine.engine.channels import Assembly, CoverageReport, EvidenceCoverage, GroundedFact
from custom_memory_engine.engine.predicates import ScopedRow
from custom_memory_engine.scope.access import ReadSet, read_predicate
from custom_memory_engine.scope.provenance import VisibleReference

SOURCE_FLOOR = 2
type Group = tuple[str, str | None]


async def readable_subjects(
    connection: AsyncConnection, ids: Sequence[str], read_set: ReadSet, *, schema_name: str
) -> dict[str, str]:
    """A readable claim does not grant visibility of its subject. Check both under session RLS."""
    versions, vp = read_predicate(read_set, "v.scope_path", "v.visibility")
    entities, ep = read_predicate(read_set, "e.scope_path", "e.visibility")
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL(
                "SELECT v.id, e.id FROM {v} v JOIN {e} e ON e.id = v.subject_entity_id "
                "AND e.user_id = v.user_id AND e.scope_path = v.scope_path "
                "WHERE v.id = ANY(%s) AND {versions} AND {entities}"
            ).format(
                v=sql.Identifier(schema_name, "memory_version"),
                e=sql.Identifier(schema_name, "entity"),
                versions=versions,
                entities=entities,
            ),
            (list(ids), *vp, *ep),
        )
        return {str(version): str(entity) for version, entity in await cursor.fetchall()}


def evidence_coverage(
    answer: Assembly, rows: Mapping[str, ScopedRow], subjects: Mapping[str, str], *, scope: str | None
) -> CoverageReport:
    """Group only rendered artifacts; an empty explicitly scoped page still reports a gap."""
    sources: dict[Group, set[tuple[str, str]]] = {}
    groups: dict[str, list[Group]] = {}
    for item in (*answer.facts, *answer.hypotheses, *answer.procedures, *answer.conflicts):
        key = item.artifact_id
        path = rows[key].scope_path
        groups[key] = [(path, None)]
        if key in subjects:
            groups[key].append((path, subjects[key]))
        for group in groups[key]:
            support = sources.setdefault(group, set())
            if isinstance(item, GroundedFact):
                support.update(
                    (ref.source_type, ref.source_id) for ref in item.provenance if isinstance(ref, VisibleReference)
                )
    if not sources and scope is not None:
        sources[scope, None] = set()
    gaps = {group for group, refs in sources.items() if len(refs) < SOURCE_FLOOR}
    evidence = tuple(
        EvidenceCoverage(path, entity, len(sources[path, entity]), SOURCE_FLOOR, (path, entity) in gaps)
        for path, entity in sorted(sources, key=lambda pair: (pair[0], pair[1] or ""))
    )
    abstained = tuple(sorted(key for key, buckets in groups.items() if not gaps.isdisjoint(buckets)))
    return replace(answer.coverage, evidence=evidence, abstained_ids=abstained)


def empty_evidence_coverage(scope: str | None) -> CoverageReport:
    """Report the coverage of a scoped empty result without needing any fetched rows."""
    return evidence_coverage(Assembly((), (), (), (), (), 0), {}, {}, scope=scope)

"""Working-memory purge: delete working episodes while retaining any cited as surviving evidence."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from psycopg import AsyncConnection, sql
from psycopg.errors import InsufficientPrivilege
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from custom_memory_engine.scope.paths import parse_scope
from custom_memory_engine.security.audit_guard import content_free_details

PURGE_EVENT = "working_purged"

# Columns that cite a memory_version as evidence: (table, cited_column, citing_column).
# Retaining cited episodes preserves derivations, conflict links, dissent lifts, and artifact provenance.
EVIDENCE_REFERENCES: tuple[tuple[str, str, str], ...] = (
    ("memory_derivation", "source_version_id", "derived_version_id"),
    ("negative_constraint", "lift_evidence_version_id", "id"),
    ("negative_constraint", "dissented_version_id", "id"),
    ("memory_conflict", "existing_version_id", "candidate_version_id"),
    ("artifact_provenance", "source_version_id", "id"),
)

# Contradiction edge origins that route grounded endpoints to the conflicts channel.
CONTRADICTION_ORIGINS = ("grounding_policy", "tier_c")


@dataclass(frozen=True, slots=True)
class PurgePlan:
    """Episodes to delete and evidence-bearing episodes to retain."""

    purged: tuple[str, ...]
    retained_as_evidence: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PurgeReceipt:
    """Content-free outcome of a working-memory purge."""

    purged_episodes: int
    retained_as_evidence: int
    recorded_at: datetime


def plan_purge(candidates: Sequence[str], citations: Iterable[tuple[str, str]]) -> PurgePlan:
    """Purge working episodes not transitively cited by any surviving row."""
    pending = list(dict.fromkeys(candidates))
    purged = set(pending)
    cites: dict[str, set[str]] = {}
    retained: list[str] = []
    for cited, citing in citations:
        if cited == citing or cited not in purged:
            continue
        cites.setdefault(citing, set()).add(cited)
        if citing not in purged:
            retained.append(cited)
    while retained:
        episode = retained.pop()
        if episode in purged:
            purged.discard(episode)
            retained.extend(cites.get(episode, ()))
    return PurgePlan(
        purged=tuple(episode for episode in pending if episode in purged),
        retained_as_evidence=tuple(episode for episode in pending if episode not in purged),
    )


async def _verify(connection: AsyncConnection, user_id: str) -> None:
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute("SELECT NULLIF(pg_catalog.current_setting('app.user_id', true), '')")
        row = await cursor.fetchone()
        if row is None or row[0] != user_id:
            raise InsufficientPrivilege("purge_user_context_mismatch")
        # The deletion lock (engine.deletion): a purge and a lineage deletion of one user never interleave.
        await cursor.execute("SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext(%s))", (user_id,))


async def purge_working(
    connection: AsyncConnection, user_id: str, scope: str, *, schema_name: str = "cme_engine"
) -> PurgeReceipt:
    """Apply rule PW-1 to the working episodes of ``scope``'s subtree, in the caller's open transaction.

    Guarantee (``I10``): the purge never removes answerability. It deletes only episodes that
    :func:`plan_purge` releases; every other row of every table is left exactly as it was.

    The candidates are locked ``FOR UPDATE`` before their citations are read. A concurrent write that would cite one
    of them (an ``infer`` naming it as a source) either commits first, and its citation then retains the episode, or
    waits for the purge and then finds its source gone. Nothing is marked or deferred: the purge, its scope event and
    the receipt are one transaction, so no intermediate state is observable.
    """
    target = parse_scope(scope)
    await _verify(connection, user_id)
    versions = sql.Identifier(schema_name, "memory_version")
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL(
                "SELECT id FROM {v} WHERE user_id = %s AND kind = 'episode' AND retention = 'working' "
                "AND pg_catalog.starts_with(scope_path, %s) ORDER BY id FOR UPDATE"
            ).format(v=versions),
            (user_id, target.text),
        )
        candidates = [str(row[0]) for row in await cursor.fetchall()]
        citations: list[tuple[str, str]] = []
        if candidates:
            for table, cited, citing in EVIDENCE_REFERENCES:
                await cursor.execute(
                    sql.SQL("SELECT {cited}, {citing} FROM {t} WHERE user_id = %s AND {cited} = ANY(%s)").format(
                        cited=sql.Identifier(cited),
                        citing=sql.Identifier(citing),
                        t=sql.Identifier(schema_name, table),
                    ),
                    (user_id, candidates),
                )
                citations.extend((str(row[0]), str(row[1])) for row in await cursor.fetchall())
            await cursor.execute(
                sql.SQL(
                    "SELECT from_id, to_id FROM {a} WHERE user_id = %s AND type = 'contradicts' "
                    "AND origin = ANY(%s) AND (from_id = ANY(%s) OR to_id = ANY(%s))"
                ).format(a=sql.Identifier(schema_name, "association")),
                (user_id, list(CONTRADICTION_ORIGINS), candidates, candidates),
            )
            for from_id, to_id in await cursor.fetchall():
                citations.extend(((str(from_id), str(to_id)), (str(to_id), str(from_id))))
        plan = plan_purge(candidates, citations)
        if plan.purged:
            # Evidence rows, embeddings and the remaining associations (relatedness) go with the row by cascade.
            await cursor.execute(
                sql.SQL("DELETE FROM {v} WHERE user_id = %s AND id = ANY(%s)").format(v=versions),
                (user_id, list(plan.purged)),
            )
        # the engine clock, as every other receipt reads it (api.runtime.now)
        await cursor.execute(sql.SQL("SELECT {}()").format(sql.Identifier(schema_name, "clock_now")))
        row = await cursor.fetchone()
        assert row is not None and isinstance(row[0], datetime)
        recorded_at = row[0]
        await cursor.execute(
            sql.SQL(
                "INSERT INTO {a} (id, user_id, memory_ref, event_type, event_at, details) "
                "VALUES (%s, %s, %s, %s, %s, %s)"
            ).format(a=sql.Identifier(schema_name, "audit_event")),
            (
                f"audit-{uuid4().hex}",
                user_id,
                uuid4().hex,
                PURGE_EVENT,
                recorded_at,
                Jsonb(
                    content_free_details(
                        {"purged_episodes": len(plan.purged), "retained_as_evidence": len(plan.retained_as_evidence)}
                    )
                ),
            ),
        )
    return PurgeReceipt(len(plan.purged), len(plan.retained_as_evidence), recorded_at)


__all__ = [
    "CONTRADICTION_ORIGINS",
    "EVIDENCE_REFERENCES",
    "PURGE_EVENT",
    "PurgePlan",
    "PurgeReceipt",
    "plan_purge",
    "purge_working",
]

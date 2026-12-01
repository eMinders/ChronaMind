"""Ground and record a Tier B refutation in one caller-scoped transaction."""

from __future__ import annotations

import hmac
import json
import re
from collections.abc import Mapping, Sequence

from psycopg import AsyncCursor, sql
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from custom_memory_engine.api.association_stats import association_stats
from custom_memory_engine.api.entry import Call, EntryError
from custom_memory_engine.api.runtime import Receipt, Runtime, new_id
from custom_memory_engine.clock import allocate_clock
from custom_memory_engine.deletion.closure import guard_verification_commit
from custom_memory_engine.engine.artifact_provenance import record_artifact_provenance
from custom_memory_engine.engine.transactions import archive_version
from custom_memory_engine.grounding.sources import DECLARED_SOURCE_TYPES, canonical_hash
from custom_memory_engine.scope.access import row_visible
from custom_memory_engine.security.audit_guard import content_free_details

type Citation = tuple[str, str, str, str]

_AUDIT_REASON_CODES = frozenset(
    {"counter_observed", "counter_evidence", "contradicted_by_observation", "contradiction_watcher"}
)


def _citations(raw: object) -> list[Citation]:
    if not isinstance(raw, Sequence) or isinstance(raw, str | bytes) or not 1 <= len(raw) <= 32:
        raise EntryError("validation_error", "counter_evidence_invalid")
    result: set[Citation] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            raise EntryError("validation_error", "counter_evidence_invalid")
        kind, ref = item.get("type"), item.get("ref")
        span, digest = item.get("span", ""), item.get("content_hash", "")
        if kind not in DECLARED_SOURCE_TYPES or not isinstance(kind, str):
            raise EntryError("validation_error", "counter_evidence_source_type_invalid")
        if not isinstance(ref, str) or not ref.strip() or len(ref) > 256 or "\x00" in ref:
            raise EntryError("validation_error", "counter_evidence_ref_invalid")
        if not isinstance(span, str) or not isinstance(digest, str):
            raise EntryError("validation_error", "counter_evidence_invalid")
        if ("span" in item and not span) or ("content_hash" in item and not re.fullmatch("[0-9a-f]{64}", digest)):
            raise EntryError("validation_error", "counter_evidence_invalid")
        result.add((kind, ref, span, digest))
    return sorted(result)


async def _ground(runtime: Runtime, cursor: AsyncCursor, call: Call, citation: Citation, scope: str) -> str:
    kind, ref, span, digest = citation
    await cursor.execute(
        sql.SQL(
            "SELECT v.id,v.scope_path,v.visibility,v.lifecycle,v.status, "
            "v.event_range @> clock_now() AND v.recorded_range @> clock_now(), "
            "e.span,e.content_hash,CASE WHEN e.source_type='turn' THEN t.content ELSE v.content END, "
            "t.role,t.occurred_at <= clock_now() "
            "FROM {v} v JOIN {e} e ON e.version_id=v.id AND e.user_id=v.user_id "
            "LEFT JOIN {t} t ON t.id=e.turn_id AND t.user_id=e.user_id "
            "WHERE (v.id=%s OR e.source_ref=%s) AND v.user_id=%s AND v.scope_path=%s AND e.source_type=%s"
        ).format(v=runtime.table("memory_version"), e=runtime.table("memory_evidence"), t=runtime.table("turn")),
        (ref, ref, call.ctx.principal, scope, kind),
    )
    visible = [r for r in await cursor.fetchall() if row_visible(call.ctx.read_set, r[1], r[2])]
    if not visible:
        raise EntryError("forbidden")
    grounded = {
        r[0]
        for r in visible
        if r[3] in ("observed", "asserted")
        and r[4] == "active"
        and r[5]
        and r[8]
        and r[6]
        and r[6] in r[8]
        and canonical_hash(r[8]) == r[7]
        and (not span or span == r[6])
        and (not digest or digest == r[7])
        and (kind != "turn" or (r[9] == "user" and r[10]))
    }
    if len(grounded) != 1:
        raise EntryError("precondition_failed", "counter_evidence_not_grounded")
    return grounded.pop()


async def refute(runtime: Runtime, call: Call) -> Receipt:
    """Withdraw the old belief and record whether a same-lineage revision survives (API §5.7)."""
    user, artifact = call.ctx.principal, str(call.arguments["artifact_id"])
    reason = call.arguments.get("reason")
    if not isinstance(reason, str) or not re.fullmatch(r"[a-z0-9_]{1,64}", reason):
        raise EntryError("validation_error", "reason_must_be_a_code")
    raw = call.arguments.get("counter_evidence")
    citations = _citations(raw)
    coordinates: list[object] = [user, artifact, reason, citations]
    association_id = None
    if reason == "contradiction_watcher":
        if not isinstance(raw, Sequence) or len(raw) != 1 or not isinstance(raw[0], Mapping):
            raise EntryError("validation_error", "association_required")
        association_id = raw[0].get("association_id")
        if not isinstance(association_id, str) or not 0 < len(association_id) <= 256:
            raise EntryError("validation_error", "association_required")
        coordinates.append(association_id)
    request = json.dumps(coordinates, separators=(",", ":")).encode()
    attempt = "refute_" + hmac.digest(runtime.deletion_key, request, "sha256").hex()
    async with runtime.session(user) as conn, conn.cursor(row_factory=tuple_row) as cursor:
        if call.ctx.expected_deletion_epoch is None:
            await cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (user,))
        else:
            await guard_verification_commit(
                conn, user, call.ctx.expected_deletion_epoch, schema_name=runtime.schema_name
            )
        await cursor.execute(
            sql.SQL(
                "SELECT event_at FROM {} WHERE id=%s AND user_id=%s AND memory_ref=%s "
                "AND event_type='lifecycle_refuted'"
            ).format(runtime.table("audit_event")),
            (attempt, user, artifact),
        )
        if prior := await cursor.fetchone():
            return Receipt(artifact, "retired", prior[0])
        if association_id is not None:
            edge = await association_stats(runtime, conn, call.ctx, association_id, lock=True)
            if not (
                edge.eligible
                and not edge.stale
                and edge.lifecycle == "inferred"
                and edge.target_id == artifact
                and edge.evidence_id == citations[0][1]
            ):
                raise EntryError("precondition_failed", "contradiction_changed")
        tick = await allocate_clock(conn, user, schema_name=runtime.schema_name)
        await cursor.execute(
            sql.SQL(
                "SELECT scope_path,visibility,lifecycle,method_id, "
                "recorded_range @> clock_now() AND event_range @> clock_now(), "
                "EXISTS (SELECT 1 FROM {d} WHERE derived_version_id=v.id AND user_id=v.user_id) "
                "FROM {v} v WHERE id=%s AND user_id=%s AND created_by=user_id AND created_tier='B' FOR UPDATE"
            ).format(v=runtime.table("memory_version"), d=runtime.table("memory_derivation")),
            (artifact, user),
        )
        target = await cursor.fetchone()
        if target is None or not row_visible(call.ctx.read_set, target[0], target[1]):
            raise EntryError("forbidden")
        if target[2] == "retired":
            raise EntryError("precondition_failed", "already_retired")
        if target[2] != "inferred" or not target[4]:
            raise EntryError("precondition_failed", "artifact_not_inferable")
        if target[3] is None or not target[5]:
            raise EntryError("precondition_failed", "method_lineage_missing")
        evidence = {await _ground(runtime, cursor, call, c, target[0]) for c in citations}
        edge_ids: list[str] = []
        for version in sorted(evidence):
            await cursor.execute(
                sql.SQL(
                    "INSERT INTO {} (id,user_id,from_id,to_id,type,weight,created_by,origin,scope_path) "
                    "VALUES (%s,%s,%s,%s,'contradicts',1.0,%s,'tier_b',%s) "
                    "ON CONFLICT (user_id,from_id,to_id,type) DO NOTHING RETURNING id"
                ).format(runtime.table("association")),
                (new_id("assoc"), user, version, artifact, user, target[0]),
            )
            if edge := await cursor.fetchone():
                await record_artifact_provenance(
                    conn,
                    user_id=user,
                    artifact_kind="association",
                    artifact_id=edge[0],
                    origin_kind="evidence_version",
                    source_version_ids=(version,),
                    created_by=user,
                    read_set=call.ctx.read_set,
                    schema_name=runtime.schema_name,
                )
            else:
                await cursor.execute(
                    sql.SQL(
                        "SELECT id FROM {} WHERE user_id=%s AND from_id=%s AND to_id=%s AND type='contradicts' "
                        "FOR SHARE"
                    ).format(runtime.table("association")),
                    (user, version, artifact),
                )
                edge = await cursor.fetchone()
                if edge is None:
                    raise EntryError("precondition_failed", "counter_evidence_changed")
            edge_ids.append(edge[0])
        # A revision is a separate, newer inference linked before withdrawing its predecessor.
        await cursor.execute(
            sql.SQL(
                "SELECT v.id,v.visibility FROM {a} a JOIN {v} v ON v.id=a.from_id AND v.user_id=a.user_id "
                "JOIN {v} old ON old.id=a.to_id AND old.user_id=a.user_id "
                "WHERE old.id=%s AND a.user_id=%s AND a.type='refines' AND v.method_id=old.method_id "
                "AND v.scope_path=old.scope_path AND v.created_by=%s AND v.created_tier='B' "
                "AND v.lifecycle='inferred' AND v.status='active' AND v.event_range @> clock_now() "
                "AND v.recorded_range @> clock_now() AND lower(v.recorded_range)>lower(old.recorded_range) "
                "ORDER BY lower(v.recorded_range) DESC, v.id"
            ).format(a=runtime.table("association"), v=runtime.table("memory_version")),
            (artifact, user, user),
        )
        successor = next(
            (v for v, vis in await cursor.fetchall() if row_visible(call.ctx.read_set, target[0], vis)), None
        )
        await cursor.execute(
            sql.SQL(
                "UPDATE {} SET recorded_range=tstzrange(lower(recorded_range),clock_now()) WHERE id=%s AND user_id=%s"
            ).format(runtime.table("memory_version")),
            (artifact, user),
        )
        await archive_version(
            conn, user_id=user, version_id=artifact, schema_name=runtime.schema_name, clock_tick=tick
        )
        await cursor.execute(
            sql.SQL(
                "UPDATE {} SET refutation_attempts=refutation_attempts+1 WHERE version_id=%s AND user_id=%s"
            ).format(runtime.table("abstraction_stats")),
            (artifact, user),
        )
        details: dict[str, object] = {
            "reason_code": reason if reason in _AUDIT_REASON_CODES else "other_refutation",
            "method_id": target[3],
            "counter_evidence_linked": len(evidence),
            "counter_evidence_supplied": len(citations),
            "counter_edge_ids": edge_ids,
            "refutation_decision": "recovered" if successor else "retired",
        }
        if successor:
            details["successor_id"] = successor
        await cursor.execute(
            sql.SQL(
                "INSERT INTO {} (id,user_id,memory_ref,event_type,event_at,details) "
                "VALUES (%s,%s,%s,'lifecycle_refuted',%s,%s)"
            ).format(runtime.table("audit_event")),
            (attempt, user, artifact, tick.instant, Jsonb(content_free_details(details))),
        )
        return Receipt(artifact, "retired", tick.instant)

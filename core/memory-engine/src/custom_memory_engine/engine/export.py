"""``export``: a durable, epoch-bound manifest of everything one caller could read (``API_V2.md`` §4.9, F11).

``API_V2.md`` says: "user-facing data export of the caller's read set; excludes content whose deletion is pending. A
snapshot made before a deletion must not be served after it (channel 11)". Three separate claims, and only the first
is obvious.

**What a snapshot is.** A manifest: the ids the caller could read, in sorted order, a SHA-256 digest over that order,
the read set's own scope paths, and the deletion epoch it was captured under. Stored as a row in ``export_snapshot``
(migration 25) under the caller's own row-level security. It is **not** a copy of the memories, and
that is the central design decision: a second copy of content is exactly what a deletion cannot reach, which is how an
export turns into a leak. Serving a snapshot re-reads through the ordinary read path, so every deletion, retraction and
expiry lands in the served result as it lands everywhere else.

**Channel 11, enforced.** ``captured_epoch`` is compared with the caller's *current* epoch (``MAX`` over the
append-only ``deletion_request`` log) on every serve under the same per-user advisory lock a deletion holds. A
deletion advances it, so every snapshot taken before it stops being servable in the same instant the deletion
commits — no trigger, no cache to invalidate, no window. Serving also re-checks every frozen id against the caller's
current read set and the artifact read policy: a revoked grant, lowered visibility or retired row refuses the whole
snapshot rather than serving a stale part of it. The refusal is a static code, never a hint about what the deletion
or access change removed.

**Bounded.** ``resource_limit`` is the contract's error for this operation, and it is real: a read set with more
artifacts than :data:`MAX_EXPORT_ARTIFACTS` is refused rather than materialised. The count is stated in the error
rather
than the ids, so a refusal reveals nothing the caller did not already have.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from psycopg import AsyncConnection, sql
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from custom_memory_engine.deletion.closure import (
    DeletionPolicyError,
    StaleDeletionEpoch,
    current_deletion_epoch,
    guard_verification_commit,
)
from custom_memory_engine.scope.access import ReadSet, Selector, read_predicate_named
from custom_memory_engine.scope.paths import MAX_READ_SCOPE_PREFIXES, ScopeError


class ExportError(ValueError):
    """A static code: never an id, a path or content."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


#: How many artifacts one export may name. High enough for a normal personal corpus, low enough that the manifest is a
#: row rather than a table: the alternative is an export that quietly returns a prefix of the caller's memory.
MAX_EXPORT_ARTIFACTS = 10_000
#: How many selectors one export may name. Matches ``API_V2.md`` §6 (``MAX_SELECTORS = 16``, ``V2-D141``).
MAX_EXPORT_SELECTORS = MAX_READ_SCOPE_PREFIXES


@dataclass(frozen=True, slots=True)
class ExportPayload:
    """A servable manifest plus the ids it names (``serve_export``, ``V2-D99``).

    ``export`` returns the content-free :class:`ExportManifest`; ``serve_export`` returns this payload, which adds
    the manifest's ``artifact_ids``.  The ids are the caller's own readable versions, so this is the only place the
    export surface names artifacts, and only while the manifest's epoch is still current (channel 11).
    """

    snapshot_id: str
    captured_epoch: int
    artifact_count: int
    manifest_digest: str
    scope_paths: tuple[str, ...]
    captured_at: datetime
    artifact_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ExportManifest:
    """The answer. Counts, a digest and paths — never an id of a memory and never content."""

    snapshot_id: str
    captured_epoch: int
    artifact_count: int
    manifest_digest: str
    scope_paths: tuple[str, ...]
    captured_at: datetime
    #: ``True`` only on the first call; a replay of the same (read set, epoch) returns ``False`` and the same id.
    created: bool = True


def manifest_digest(ids: Sequence[str]) -> str:
    """SHA-256 over the sorted ids, newline-joined. Deterministic, and independent of the order the read produced."""
    digest = hashlib.sha256()
    for artifact_id in sorted(ids):
        digest.update(artifact_id.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def parse_selector(item: object) -> Selector:
    """Parse one canonical or structured ``ScopeSelector`` (``API_V2.md`` §6, ``V2-D141``).

    Accepts:
    - a canonical scope path string ``"/u/alice/"`` (``subtree`` over all visibilities);
    - ``{"kind": "exact", "path": "..."}`` or ``{"exact": "..."}``;
    - ``{"kind": "subtree", "path": "..."}`` or ``{"subtree": "..."}``;
    - ``{"kind": "with_visibility", "path": "...", "visibilities": [...]}`` or
      ``{"with_visibility": {"path": "...", "visibilities": [...]}}``;
    - ``{"path": "...", "mode"?: "subtree"|"exact", "visibilities"?: [...]}``.
    """
    if isinstance(item, Selector):
        return item
    if isinstance(item, str):
        return Selector.subtree(item)
    if not isinstance(item, Mapping):
        raise ScopeError("selector_invalid")
    keys = set(item)
    if not keys:
        raise ScopeError("selector_invalid")
    if "kind" in item:
        kind = item.get("kind")
        if kind == "exact":
            if not keys <= {"kind", "path"} or "path" not in item:
                raise ScopeError("selector_invalid")
            return Selector.exact(item["path"])
        if kind == "subtree":
            if not keys <= {"kind", "path"} or "path" not in item:
                raise ScopeError("selector_invalid")
            return Selector.subtree(item["path"])
        if kind == "with_visibility":
            if keys != {"kind", "path", "visibilities"}:
                raise ScopeError("selector_invalid")
            vis = item["visibilities"]
            if not isinstance(vis, Sequence) or isinstance(vis, str | bytes):
                raise ScopeError("selector_visibility_invalid")
            return Selector.with_visibility(item["path"], vis)
        raise ScopeError("selector_mode_invalid")
    if keys == {"exact"}:
        return Selector.exact(item["exact"])
    if keys == {"subtree"}:
        return Selector.subtree(item["subtree"])
    if keys == {"with_visibility"}:
        spec = item["with_visibility"]
        if not isinstance(spec, Mapping) or set(spec) != {"path", "visibilities"}:
            raise ScopeError("selector_invalid")
        vis = spec["visibilities"]
        if not isinstance(vis, Sequence) or isinstance(vis, str | bytes):
            raise ScopeError("selector_visibility_invalid")
        return Selector.with_visibility(spec["path"], vis)
    if "path" in item and keys <= {"path", "mode", "visibilities"}:
        mode = item.get("mode", "subtree")
        if "visibilities" in item:
            vis = item["visibilities"]
            if not isinstance(vis, Sequence) or isinstance(vis, str | bytes):
                raise ScopeError("selector_visibility_invalid")
            return Selector.of(item["path"], vis, mode)
        return Selector.of(item["path"], mode=mode)
    raise ScopeError("selector_invalid")


def parse_selectors(value: object) -> tuple[Selector, ...]:
    """Parse 1..``MAX_EXPORT_SELECTORS`` selectors, raising ``ExportError`` with static codes."""
    if value is None:
        raise ExportError("selectors_required")
    if not isinstance(value, Sequence) or isinstance(value, str | bytes):
        raise ExportError("selectors_invalid")
    if not value:
        raise ExportError("selectors_invalid")
    if len(value) > MAX_EXPORT_SELECTORS:
        raise ExportError("read_prefix_limit_exceeded")
    parsed: list[Selector] = []
    for item in value:
        try:
            parsed.append(parse_selector(item))
        except ScopeError as exc:
            if exc.code.startswith("scope_") or exc.code.startswith("user_id_"):
                raise ExportError("selector_invalid_scope") from None
            raise ExportError("selectors_invalid") from None
    return tuple(dict.fromkeys(parsed))


def selectors(value: object) -> tuple[str, ...]:
    """The request's ``selectors``: 1..16 scope paths. A selector is a *request*, never a permission."""
    parsed = parse_selectors(value)
    return tuple(dict.fromkeys(selector.path.text for selector in parsed))


async def _readable_ids(connection: AsyncConnection, read_set: ReadSet, schema_name: str) -> tuple[str, ...]:
    """Every artifact the read set admits, sorted, bounded by one past the cap so truncation is *detected*.

    One statement, no channels, no ranking: an export reports what exists, so the read predicate is the whole of the
    filter (a relevance query here would export a page, not a corpus). The retired and tombstoned rows are excluded by
    the same predicate every read uses, so an export can never contain something ``query`` would not return.
    """
    read_filter, parameters = read_predicate_named(read_set, "m.scope_path", "m.visibility")
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL(
                "SELECT m.id FROM {v} AS m WHERE {where} "
                "AND m.status = 'active' AND m.lifecycle IS NOT NULL AND m.lifecycle <> 'retired' "
                "AND m.recorded_range IS NOT NULL AND upper_inf(m.recorded_range) "
                "ORDER BY m.id LIMIT %(cap)s"
            ).format(v=sql.Identifier(schema_name, "memory_version"), where=read_filter),
            {**parameters, "cap": MAX_EXPORT_ARTIFACTS + 1},
        )
        return tuple(str(row[0]) for row in await cursor.fetchall())


async def export_snapshot(
    connection: AsyncConnection,
    *,
    user_id: str,
    read_set: ReadSet,
    selected: tuple[str, ...],
    schema_name: str = "cme_engine",
) -> ExportManifest:
    """Capture the manifest, or return the existing one for an unchanged read set at the same epoch.

    The replay rule is what makes a retried export cheap and honest: the same read set at the same deletion epoch
    produces an identical manifest, so the row already there *is* the answer and re-inserting would mint a second id
    for the same content-free fact. A new deletion epoch always produces a new row, because the old one is no longer
    servable.
    """
    if not isinstance(user_id, str) or not user_id.strip():
        raise ExportError("nonblank_user_id_required")
    ids = await _readable_ids(connection, read_set, schema_name)
    if len(ids) > MAX_EXPORT_ARTIFACTS:
        raise ExportError("export_exceeds_artifact_limit")
    epoch = await current_deletion_epoch(connection, user_id, schema_name=schema_name)
    digest = manifest_digest(ids)
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL(
                "SELECT id, captured_epoch, artifact_count, manifest_digest, scope_paths, captured_at"
                " FROM {t} WHERE user_id = %s AND captured_epoch = %s AND manifest_digest = %s"
                " ORDER BY captured_at DESC, id DESC LIMIT 1"
            ).format(t=sql.Identifier(schema_name, "export_snapshot")),
            (user_id, epoch, digest),
        )
        found = await cursor.fetchone()
    if found is not None:
        return ExportManifest(
            snapshot_id=str(found[0]),
            captured_epoch=int(found[1]),
            artifact_count=int(found[2]),
            manifest_digest=str(found[3]),
            scope_paths=tuple(str(path) for path in found[4]),
            captured_at=found[5],
            created=False,
        )
    snapshot_id = snapshot_id_for(user_id, epoch, digest)
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL(
                "INSERT INTO {t} (id, user_id, captured_epoch, artifact_count, manifest_digest, artifact_ids,"
                " scope_paths) VALUES (%s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (id) DO NOTHING RETURNING captured_at"
            ).format(t=sql.Identifier(schema_name, "export_snapshot")),
            (
                snapshot_id,
                user_id,
                epoch,
                len(ids),
                digest,
                # The manifest's own `artifact_ids` column (a JSON array, CHECKed by the table), not an audit row:
                # the export's subject matter, stored under the caller's RLS, never in `audit_event`.
                Jsonb(list(ids)),
                list(selected),
            ),
        )
        inserted = await cursor.fetchone()
        if inserted is None:
            # The id is content-addressed over (user, epoch, digest), so a conflict means a concurrent identical export
            # by this same user at this same epoch: the answer is that row, not an error. Another user, or another
            # epoch, can never collide (PR #241 review: the digest alone made both happen).
            await cursor.execute(
                sql.SQL("SELECT captured_at FROM {t} WHERE user_id = %s AND id = %s").format(
                    t=sql.Identifier(schema_name, "export_snapshot")
                ),
                (user_id, snapshot_id),
            )
            row = await cursor.fetchone()
            captured_at = row[0] if row is not None else None
        else:
            captured_at = inserted[0]
    if captured_at is None:
        raise ExportError("snapshot_not_recorded")
    return ExportManifest(snapshot_id, epoch, len(ids), digest, selected, captured_at)


def snapshot_id_for(user_id: str, epoch: int, digest: str) -> str:
    """The manifest id: a hash over **(user, epoch, digest)**, the three facts that make two manifests the same one.

    The digest alone is not an identity. Two users with identical readable sets (most simply both empty) hash alike,
    and `id` is a global primary key, so the second user's insert collided with a row RLS hides from them. And the same
    user's identical read set at a *new* epoch collided with the old row, which records the old epoch and is therefore
    unservable — `export` handed back an id that `serve_snapshot` could never answer. A NUL separator keeps the fields
    unambiguous; opaque in form, because a user id must not be readable from a manifest handle.
    """
    material = f"{user_id}\0{epoch}\0{digest}".encode()
    return "exp-" + hashlib.sha256(material).hexdigest()[:32]


async def _manifest_ids_readable(
    connection: AsyncConnection, read_set: ReadSet, ids: Sequence[str], schema_name: str
) -> bool:
    """Whether every frozen manifest id is still an active, non-retired row inside the caller's current read set.

    The read predicate and lifecycle filters are the same ones :func:`_readable_ids` uses for a fresh export, so
    serving can never return an id that a fresh export would omit. A revoked grant, a lowered visibility or a
    concurrent RLS change makes at least one id vanish and refuses the whole snapshot.
    """
    if not ids:
        return True
    read_filter, parameters = read_predicate_named(read_set, "m.scope_path", "m.visibility")
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL(
                "SELECT m.id FROM {v} AS m WHERE {where} "
                "AND m.id = ANY(%(ids)s::text[]) "
                "AND m.status = 'active' AND m.lifecycle IS NOT NULL AND m.lifecycle <> 'retired' "
                "AND m.recorded_range IS NOT NULL AND upper_inf(m.recorded_range)"
            ).format(v=sql.Identifier(schema_name, "memory_version"), where=read_filter),
            {**parameters, "ids": list(ids)},
        )
        readable = {str(row[0]) for row in await cursor.fetchall()}
    return readable == set(ids)


async def serve_snapshot(
    connection: AsyncConnection,
    *,
    user_id: str,
    snapshot_id: str,
    read_set: ReadSet,
    schema_name: str = "cme_engine",
) -> tuple[ExportManifest, tuple[str, ...]]:
    """Read one manifest back, refusing it if a deletion has intervened or any id is no longer readable.

    ``guard_verification_commit`` is the same lock-plus-epoch guard a verification commit uses (``F5``): it takes
    the per-user advisory lock ``delete_memory`` holds before comparing the epoch, and the transaction keeps that lock
    until commit. A serve racing a deletion therefore either commits before it or is refused after it; there is no
    third outcome. After the guard, the frozen ids are re-checked against the caller's current read set under the
    same transaction."""
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL(
                "SELECT captured_epoch, artifact_count, manifest_digest, scope_paths, captured_at, artifact_ids"
                " FROM {t} WHERE user_id = %s AND id = %s"
            ).format(t=sql.Identifier(schema_name, "export_snapshot")),
            (user_id, snapshot_id),
        )
        row = await cursor.fetchone()
    if row is None:
        raise ExportError("snapshot_not_found")
    captured_epoch = int(row[0])
    ids = tuple(str(item) for item in (row[5] or []))
    if manifest_digest(ids) != str(row[2]) or len(ids) != int(row[1]) or len(set(ids)) != len(ids):
        # A manifest that does not match its own digest is not a manifest. The append-only trigger makes this
        # unreachable in practice; checking it anyway means the serve never trusts a row more than arithmetic.
        raise ExportError("snapshot_manifest_is_inconsistent")
    try:
        await guard_verification_commit(connection, user_id, captured_epoch, schema_name=schema_name)
    except StaleDeletionEpoch:
        raise ExportError("snapshot_invalidated_by_a_deletion") from None
    except DeletionPolicyError:
        raise ExportError("snapshot_not_servable") from None
    if not await _manifest_ids_readable(connection, read_set, ids, schema_name):
        raise ExportError("snapshot_not_readable")
    return (
        ExportManifest(
            snapshot_id, captured_epoch, int(row[1]), str(row[2]), tuple(str(p) for p in row[3]), row[4], False
        ),
        ids,
    )


__all__ = [
    "MAX_EXPORT_ARTIFACTS",
    "MAX_EXPORT_SELECTORS",
    "ExportError",
    "ExportManifest",
    "ExportPayload",
    "export_snapshot",
    "manifest_digest",
    "parse_selector",
    "parse_selectors",
    "selectors",
    "serve_snapshot",
    "snapshot_id_for",
]

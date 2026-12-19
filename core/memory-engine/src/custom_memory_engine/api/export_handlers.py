"""The ``export`` handler: the caller's read set as a durable manifest (``API_V2.md`` §4.9).

Same contract as the other handlers: reached only through :meth:`~custom_memory_engine.api.entry.Engine.call`, run as
the
authenticated caller under the restricted role, static errors only. ``API_V2.md`` gives this operation one error of its
own — ``resource_limit`` — which is what :func:`engine.export.export_snapshot` raises when a read set is too large to
name in one manifest, rather than answering with a silent prefix.

**The read set is the request, not the permission.** ``selectors`` is a list of scope paths; each is re-anchored inside
the caller's resolved read set by the same intersection every other read uses
(:func:`~custom_memory_engine.scope.access.read_predicate_named`), so naming a stranger's scope exports nothing from
it.
``max(entry)` is deliberately *not* done here: an empty intersection is a legal, empty manifest ("you can read nothing
there"), which is a truthful answer and not an error — the same choice the empty-read-set path of ``query`` makes.

**Tier C only.** Export is a bulk read, and ``TB9`` keeps bulk reads out of Tier B entirely; a Tier B credential never
reaches this handler (the entry point answers ``forbidden``). That is why the manifest's scope paths are written from
the
*re-anchored* read set rather than from the raw request: the stored record must describe what was actually exported.
"""

from __future__ import annotations

from collections.abc import Mapping

from custom_memory_engine.api.entry import Call, Engine, EntryError, Handler
from custom_memory_engine.api.runtime import Runtime
from custom_memory_engine.engine.export import (
    ExportError,
    ExportManifest,
    ExportPayload,
    export_snapshot,
    parse_selectors,
    served_scopes,
    serve_snapshot,
)
from custom_memory_engine.scope.access import ReadEntry, ReadSet, Selector, SelectorMode


class ExportHandlers:
    """The ``export`` operation bound to one :class:`Runtime`."""

    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime

    async def export(self, call: Call) -> ExportManifest:
        """Capture (or replay) the manifest of everything this caller may read inside ``selectors``."""
        try:
            requested = parse_selectors(call.arguments.get("selectors"))
        except ExportError as exc:
            code = "resource_limit" if exc.code == "read_prefix_limit_exceeded" else "validation_error"
            raise EntryError(code, exc.code) from None
        user = call.ctx.principal
        read_set = self._narrow(call.ctx.read_set, requested)
        selected_paths = tuple(dict.fromkeys(selector.path.text for selector in requested))
        async with self.runtime.session(user) as connection:
            try:
                return await export_snapshot(
                    connection,
                    user_id=user,
                    read_set=read_set,
                    selected=selected_paths,
                    schema_name=self.runtime.schema_name,
                )
            except ExportError as exc:
                code = "resource_limit" if exc.code == "export_exceeds_artifact_limit" else "validation_error"
                raise EntryError(code, exc.code) from exc

    async def serve_export(self, call: Call) -> ExportPayload:
        """Serve one manifest captured by the caller, unless a deletion has advanced its epoch (channel 11)."""
        snapshot_id = call.arguments.get("snapshot_id")
        if not isinstance(snapshot_id, str) or not snapshot_id.strip():
            raise EntryError("validation_error", "snapshot_id_required")
        user = call.ctx.principal
        async with self.runtime.session(user) as connection:
            try:
                manifest, ids = await serve_snapshot(
                    connection,
                    user_id=user,
                    snapshot_id=snapshot_id,
                    schema_name=self.runtime.schema_name,
                )
                # Same transaction as the epoch check, so the deletion lock taken there is still held here.
                scopes = await served_scopes(
                    connection,
                    read_set=call.ctx.read_set,
                    ids=ids,
                    schema_name=self.runtime.schema_name,
                )
            except ExportError as exc:
                if exc.code == "snapshot_not_found":
                    # RLS hides another caller's manifest exactly like an absent one (T-11, T-18).
                    raise EntryError("forbidden") from None
                raise EntryError("precondition_failed", exc.code) from exc
        return ExportPayload(
            snapshot_id=manifest.snapshot_id,
            captured_epoch=manifest.captured_epoch,
            artifact_count=manifest.artifact_count,
            manifest_digest=manifest.manifest_digest,
            scope_paths=manifest.scope_paths,
            captured_at=manifest.captured_at,
            artifact_ids=ids,
            read_scope_paths=scopes,
        )

    @staticmethod
    def _narrow(read_set: ReadSet, requested: tuple[str | Selector, ...]) -> ReadSet:
        """The caller's own entries that cover the requested selectors, re-anchored at each request.

        The caller's read set was already resolved from the namespace and the active grants (the host does it before
        the call, and ``Engine.call`` carries it). This keeps only the entries that cover the request, intersecting
        visibilities and narrowing mode (an ``exact`` request or held entry stays ``exact``) so a selector narrows
        and never widens; re-resolving from the grant table here would double-apply that lookup and could disagree
        with the read set the rest of the call is using.
        """
        entries: list[ReadEntry] = []
        for item in requested:
            selector = item if isinstance(item, Selector) else Selector.subtree(item)
            path = selector.path.text
            for entry in read_set.entries:
                if path == entry.path:
                    visibilities = entry.visibilities & selector.visibilities
                    if not visibilities:
                        continue
                    mode: SelectorMode = "exact" if (entry.mode == "exact" or selector.mode == "exact") else "subtree"
                    entries.append(ReadEntry(path, visibilities, mode))
                elif entry.mode == "subtree" and path.startswith(entry.path):
                    # A held subtree entry admits `private` only at its own anchor (`row_visible` / `_read_clauses`),
                    # never at descendants; strip `private` before re-anchoring to a descendant path.
                    visibilities = (entry.visibilities - {"private"}) & selector.visibilities
                    if not visibilities:
                        continue
                    entries.append(ReadEntry(path, visibilities, selector.mode))
        # An empty result is a real answer: the caller can read nothing inside those paths. `read_predicate_named`
        # turns an empty read set into `false`, so the manifest is empty rather than a prefix of someone else's.
        return ReadSet(tuple(entries), ())


def register_export_handlers(engine: Engine, runtime: Runtime) -> ExportHandlers:
    """Wire ``export`` onto ``engine``. The entry point's contract owns the tier and the condition codes."""
    handlers = ExportHandlers(runtime)
    table: Mapping[str, Handler] = {"export": handlers.export, "serve_export": handlers.serve_export}
    for name, handler in table.items():
        engine.register(name, handler)
    return handlers


__all__ = ["ExportHandlers", "register_export_handlers"]

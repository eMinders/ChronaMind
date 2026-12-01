"""C-025. Consume a budgeted stream of link receipts supplied by the reflection scheduler."""

import asyncio
import hashlib
import json
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Literal, Protocol, cast

from chronamind_cognition.candidates import Context, PublicAPI


class _Association(Protocol):
    association_id: str
    evidence_type: str | None
    target_id: str
    evidence_id: str
    eligible: bool
    lifecycle: str
    stale: bool


type Action = Literal["confirm", "reverify", "refute", "refuse"]


@dataclass(frozen=True, slots=True)
class Notification:
    action: Action
    artifact_id: str
    evidence_id: str
    notification_key: str


def _digest(*values: str) -> str:
    return hashlib.sha256(json.dumps(values, ensure_ascii=True).encode()).hexdigest()


class WatchJournal:
    """Cognition-local notification receipts, shared by scheduler retries and workers. IDs are digested on disk."""

    def __init__(self, path: Path) -> None:
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS notifications ("
                "key TEXT PRIMARY KEY, action TEXT, evidence TEXT, target TEXT)"
            )

    def seen(self, key: str) -> bool:
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT 1 FROM notifications WHERE key=?", (key,)).fetchone() is not None

    def record(self, notice: Notification) -> bool:
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute(
                "INSERT INTO notifications VALUES (?,?,?,?) ON CONFLICT(key) DO NOTHING",
                (notice.notification_key, notice.action, _digest(notice.evidence_id), _digest(notice.artifact_id)),
            )
            return row.rowcount == 1


async def watch_contradictions[C: Context](
    engine: PublicAPI[C], ctx: C, association_ids: Iterable[str], *, journal: WatchJournal, budget: int = 16
) -> tuple[Notification, ...]:
    """Consume at most ``budget`` receipts in scheduler order, including duplicates and refused edges.

    Return confirmation and re-verification work to the scheduler. Only a fresh owned inference can be retired.
    The engine rechecks the edge in its write transaction. Each committed retirement has a database audit event.
    """
    if ctx.tier != "B" or not ctx.write_scope.startswith(f"/u/{ctx.principal}/"):
        raise PermissionError("tier_b_own_scope_required")
    if type(budget) is not int or not 0 <= budget <= 32 or isinstance(association_ids, (str, bytes)):
        raise ValueError("watcher_budget_invalid")
    if not budget:
        return ()
    notices: list[Notification] = []
    for edge_id in islice(association_ids, budget):
        if not isinstance(edge_id, str) or not edge_id.strip() or len(edge_id) > 256 or "\x00" in edge_id:
            raise ValueError("association_id_invalid")
        edge: _Association | None = None
        action: Action = "refuse"
        key = ""
        try:
            edge = cast(_Association, await engine.call(ctx, "stats", {"artifact_id": edge_id}))
            if getattr(edge, "association_id", None) != edge_id:
                continue
            action: Action
            if edge.lifecycle == "retired":
                continue
            if not edge.eligible:
                action = "refuse"
            elif edge.lifecycle in ("observed", "asserted"):
                action = "confirm"
            elif edge.lifecycle == "inferred":
                action = "reverify" if edge.stale else "refute"
            else:
                action = "refuse"
            key = _digest(ctx.principal, ctx.write_scope, edge_id, action)
            if await asyncio.to_thread(journal.seen, key):
                continue
            if action == "refute":
                await engine.call(
                    ctx,
                    "refute",
                    {
                        "artifact_id": edge.target_id,
                        "reason": "contradiction_watcher",
                        "counter_evidence": [
                            {"type": edge.evidence_type, "ref": edge.evidence_id, "association_id": edge_id}
                        ],
                    },
                )
        except Exception as error:
            if getattr(error, "code", None) == "forbidden":
                continue
            if getattr(error, "code", None) == "precondition_failed":
                if getattr(error, "detail", None) not in {
                    "contradiction_changed",
                    "artifact_not_inferable",
                    "already_retired",
                }:
                    raise
            else:
                raise
            if edge is not None:
                notice = Notification(action, edge.target_id, edge.evidence_id, key)
                if await asyncio.to_thread(journal.record, notice):
                    notices.append(notice)
            continue
        assert edge is not None
        notice = Notification(action, edge.target_id, edge.evidence_id, key)
        if await asyncio.to_thread(journal.record, notice):
            notices.append(notice)
    return tuple(notices)

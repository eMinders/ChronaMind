"""Deterministic contradiction handling for development workflows.

The watcher consumes readable association metadata and produces a bounded plan. It never reads content,
reclassifies an association, or writes the database. Applying a plan goes back through ``Engine.call``.
An inferred artifact may be refuted when its lineage belongs to the caller. Grounded artifacts receive a
confirmation prompt, and stale artifacts receive a re-verification action.
"""

from __future__ import annotations

from collections.abc import Awaitable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from custom_memory_engine.api.entry import CallerContext

WatcherAction = Literal["refute", "confirm", "reverify", "refuse", "duplicate"]


class PublicCall(Protocol):
    def __call__(self, ctx: CallerContext, operation: str, arguments: Mapping[str, object]) -> Awaitable[object]: ...


@dataclass(frozen=True, slots=True)
class Contradiction:
    """Content-free metadata for one readable contradiction edge."""

    association_id: str
    artifact_id: str
    evidence_id: str
    evidence_type: str
    artifact_scope: str
    evidence_scope: str
    artifact_lifecycle: str
    artifact_owner: str
    caller: str
    origin: str
    evidence_recorded_at: datetime
    artifact_recorded_at: datetime
    stale: bool = False
    protected: bool = False
    evidence_readable: bool = True
    artifact_readable: bool = True
    provenance_closed: bool = True


@dataclass(frozen=True, slots=True)
class WatchDecision:
    """A deterministic action and its content-free idempotency key."""

    action: WatcherAction
    artifact_id: str
    notification_key: str
    reason: str


@dataclass(frozen=True, slots=True)
class WatchReport:
    decisions: tuple[WatchDecision, ...]
    applied: tuple[object, ...]
    skipped: int


def _key(item: Contradiction) -> str:
    return f"contradiction:{item.association_id}:{item.artifact_id}:{item.evidence_id}"


def decide_contradiction(item: Contradiction) -> WatchDecision:
    """Choose safe handling without inspecting or returning artifact content."""
    key = _key(item)
    if not item.artifact_readable or not item.evidence_readable:
        return WatchDecision("refuse", item.artifact_id, key, "unreadable_evidence")
    if item.artifact_scope != item.evidence_scope:
        return WatchDecision("refuse", item.artifact_id, key, "scope_mismatch")
    if item.evidence_recorded_at < item.artifact_recorded_at:
        return WatchDecision("refuse", item.artifact_id, key, "temporal_order_invalid")
    if not item.provenance_closed:
        return WatchDecision("refuse", item.artifact_id, key, "provenance_incomplete")
    if item.protected:
        return WatchDecision("refuse", item.artifact_id, key, "protected_attribute")
    if item.stale:
        return WatchDecision("reverify", item.artifact_id, key, "stale_contradiction")
    if item.artifact_lifecycle in {"observed", "asserted"}:
        return WatchDecision("confirm", item.artifact_id, key, "grounded_artifact")
    if item.artifact_lifecycle == "inferred" and item.artifact_owner == item.caller:
        return WatchDecision("refute", item.artifact_id, key, "owned_inference")
    return WatchDecision("refuse", item.artifact_id, key, "lineage_not_owned")


def plan_contradictions(
    items: Iterable[Contradiction], *, seen_keys: Iterable[str] = (), budget: int = 16
) -> tuple[WatchDecision, ...]:
    """Return stable, bounded decisions and suppress repeated notifications."""
    if type(budget) is not int or budget < 0:
        raise ValueError("watcher_budget_invalid")
    if budget == 0:
        return ()
    seen = set(seen_keys)
    decisions: list[WatchDecision] = []
    for item in sorted(items, key=lambda value: (value.artifact_id, value.association_id, value.evidence_id)):
        decision = decide_contradiction(item)
        if decision.notification_key in seen:
            continue
        seen.add(decision.notification_key)
        decisions.append(decision)
        if len(decisions) == budget:
            break
    return tuple(decisions)


async def watch_contradictions(
    call: PublicCall,
    ctx: CallerContext,
    items: Iterable[Contradiction],
    *,
    seen_keys: Iterable[str] = (),
    budget: int = 16,
) -> WatchReport:
    """Apply refutations through the public API and return non-mutating decisions for other actions."""
    item_list = tuple(items)
    decisions = plan_contradictions(item_list, seen_keys=seen_keys, budget=budget)
    applied: list[object] = []
    for decision in decisions:
        if decision.action != "refute":
            continue
        item = next(item for item in item_list if _key(item) == decision.notification_key)
        applied.append(
            await call(
                ctx,
                "refute",
                {
                    "artifact_id": item.artifact_id,
                    "counter_evidence": [{"type": item.evidence_type, "ref": item.evidence_id}],
                    "reason": "contradiction_watcher",
                },
            )
        )
    return WatchReport(decisions, tuple(applied), 0)


__all__ = [
    "Contradiction",
    "PublicCall",
    "WatchDecision",
    "WatchReport",
    "decide_contradiction",
    "plan_contradictions",
    "watch_contradictions",
]

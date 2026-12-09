"""Pure, deterministic retrieval planner: maps a query intent and read set to an explicit :class:`Plan`.

Planning performs no I/O and reads no clock; execution is handled separately by ``ReadHandlers.execute_plan``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

from custom_memory_engine.scope.access import ReadSet

if TYPE_CHECKING:
    # Kept type-only so planning stays free of database/connection imports.
    from custom_memory_engine.engine.predicates import QueryMode

STAGES: tuple[str, ...] = ("plan", "candidate_generation", "expansion", "filter_rerank", "assemble")
ASSOCIATION_EXPANSION = "association"
DEFAULT_HOP_BUDGET = 1
TEMPORAL_INDEX = "memory_version_temporal_idx"

type Route = Literal["channels", "audit"]
MODES: frozenset[str] = frozenset({"current_state", "historical_as_of", "historical_window", "audit_as_of", "change"})
CHANGE_MODE = "change"

TEMPORAL_RECALL = "temporal"
HYBRID_RECALL = "hybrid"
RECALL_MODES: frozenset[str] = frozenset({TEMPORAL_RECALL, HYBRID_RECALL})
MAX_QUERY_TEXT = 8192

type PlanMode = QueryMode | Literal["change"]
PLAN_INTENT_REFUSED = "intent_not_planned"


class PlanningError(ValueError):
    """Static error code raised when a query intent cannot be planned."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Intent:
    """Validated query intent derived directly from request fields (never includes engine clock ρ)."""

    mode: PlanMode
    limit: int
    scope: str | None = None
    target_time: datetime | None = None
    belief_time: datetime | None = None
    window_start: datetime | None = None
    window_end: datetime | None = None
    text: str | None = None

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise PlanningError(PLAN_INTENT_REFUSED)
        if isinstance(self.limit, bool) or not isinstance(self.limit, int) or self.limit < 1:
            raise PlanningError(PLAN_INTENT_REFUSED)
        if self.text is not None and (
            not isinstance(self.text, str) or not self.text.strip() or len(self.text) > MAX_QUERY_TEXT
        ):
            raise PlanningError(PLAN_INTENT_REFUSED)


@dataclass(frozen=True, slots=True)
class ReadScope:
    """One authorized read selector, frozen so a plan can carry (and replay) it.

    ``visibilities`` is a **sorted tuple**, not a set: a set would serialise in iteration order and break the byte
    equality criterion 2 asserts.
    """

    path: str
    mode: str
    visibilities: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.mode not in ("subtree", "exact"):
            raise PlanningError(PLAN_INTENT_REFUSED)
        if not self.path:
            raise PlanningError(PLAN_INTENT_REFUSED)


def read_scopes(read_set: ReadSet) -> tuple[ReadScope, ...]:
    """The read set as plan-carriable scopes, in a **total order** (by path, then mode).

    The order is the plan's, not the read set's, so two structurally equal read sets built in different insertion
    orders produce the same bytes. Visibilities are sorted for the same reason.
    """
    return tuple(
        sorted(
            (ReadScope(entry.path, entry.mode, tuple(sorted(entry.visibilities))) for entry in read_set.entries),
            key=lambda scope: (scope.path, scope.mode),
        )
    )


@dataclass(frozen=True, slots=True)
class Plan:
    """Immutable, deterministic, JSON-serialisable description of a staged retrieval."""

    mode: PlanMode
    route: Route
    index: str
    filters: tuple[str, ...]
    expansion: str
    hop_budget: int
    rows: int
    scopes: tuple[ReadScope, ...]
    target_time: str | None = None
    belief_time: str | None = None
    window_start: str | None = None
    window_end: str | None = None
    scope: str | None = None
    recall: str = TEMPORAL_RECALL
    query_digest: str | None = None
    stages: tuple[str, ...] = STAGES

    def __post_init__(self) -> None:
        if self.route not in ("channels", "audit"):
            raise PlanningError(PLAN_INTENT_REFUSED)
        if self.recall not in RECALL_MODES:
            raise PlanningError(PLAN_INTENT_REFUSED)
        if (self.recall == HYBRID_RECALL) != (self.query_digest is not None):
            raise PlanningError(PLAN_INTENT_REFUSED)
        if self.query_digest is not None and (not isinstance(self.query_digest, str) or len(self.query_digest) != 64):
            raise PlanningError(PLAN_INTENT_REFUSED)
        if (self.route == "audit") != (self.mode == "audit_as_of"):
            raise PlanningError(PLAN_INTENT_REFUSED)
        if isinstance(self.rows, bool) or not isinstance(self.rows, int) or self.rows < 1:
            raise PlanningError(PLAN_INTENT_REFUSED)
        if (
            self.filters != _filters_for(self.mode)
            or self.index != TEMPORAL_INDEX
            or self.expansion not in ("none", ASSOCIATION_EXPANSION)
        ):
            raise PlanningError(PLAN_INTENT_REFUSED)
        if isinstance(self.hop_budget, bool) or not isinstance(self.hop_budget, int):
            raise PlanningError(PLAN_INTENT_REFUSED)
        if self.expansion == "none" and self.hop_budget != 0:
            raise PlanningError(PLAN_INTENT_REFUSED)
        if self.mode == CHANGE_MODE and self.expansion != "none":
            raise PlanningError(PLAN_INTENT_REFUSED)
        if self.mode == CHANGE_MODE and self.recall != TEMPORAL_RECALL:
            raise PlanningError(PLAN_INTENT_REFUSED)
        if self.route == "audit" and self.recall != TEMPORAL_RECALL:
            raise PlanningError(PLAN_INTENT_REFUSED)
        if self.expansion == ASSOCIATION_EXPANSION and self.hop_budget < 1:
            raise PlanningError(PLAN_INTENT_REFUSED)
        present = {
            name
            for name in ("target_time", "belief_time", "window_start", "window_end")
            if getattr(self, name) is not None
        }
        if present != _INSTANTS[self.mode]:
            raise PlanningError(PLAN_INTENT_REFUSED)
        if self.stages != STAGES:
            raise PlanningError(PLAN_INTENT_REFUSED)

    def to_dict(self) -> dict[str, object]:
        """Serialize in declared key order for deterministic replay."""
        return {
            "mode": self.mode,
            "route": self.route,
            "index": self.index,
            "filters": list(self.filters),
            "expansion": self.expansion,
            **({"hop_budget": self.hop_budget} if self.expansion != "none" else {}),
            "rows": self.rows,
            "scopes": [{"path": s.path, "mode": s.mode, "visibilities": list(s.visibilities)} for s in self.scopes],
            "target_time": self.target_time,
            "belief_time": self.belief_time,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "scope": self.scope,
            **({"recall": self.recall, "query_digest": self.query_digest} if self.recall == HYBRID_RECALL else {}),
            "stages": list(self.stages),
        }

    def instant(self, name: str) -> datetime | None:
        """Return a named plan instant as an aware UTC ``datetime``."""
        raw = getattr(self, name)
        return None if raw is None else datetime.fromisoformat(raw)

    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> Plan:
        """Reconstruct and validate a previously serialized plan."""
        try:
            mode = payload["mode"]
            route = payload["route"]
            index = payload["index"]
            filters = payload["filters"]
            expansion = payload["expansion"]
            if "hop_budget" in payload:
                hop_budget = payload["hop_budget"]
            elif expansion == "none":
                hop_budget = 0
            else:
                raise PlanningError(PLAN_INTENT_REFUSED)
            rows = payload["rows"]
            scopes = payload["scopes"]
            stages = payload["stages"]
            recall = payload.get("recall", TEMPORAL_RECALL)
            query_digest = payload.get("query_digest")
        except KeyError as exc:
            raise PlanningError(PLAN_INTENT_REFUSED) from exc
        if (
            not isinstance(mode, str)
            or mode not in MODES
            or not isinstance(route, str)
            or not isinstance(index, str)
            or not isinstance(expansion, str)
            or not isinstance(hop_budget, int)
            or isinstance(hop_budget, bool)
            or not isinstance(rows, int)
            or isinstance(rows, bool)
            or not isinstance(filters, Sequence)
            or not isinstance(stages, Sequence)
            or not isinstance(scopes, Sequence)
            or not isinstance(recall, str)
        ):
            raise PlanningError(PLAN_INTENT_REFUSED)
        if query_digest is not None and not isinstance(query_digest, str):
            raise PlanningError(PLAN_INTENT_REFUSED)
        if not all(isinstance(item, str) for item in filters) or not all(isinstance(item, str) for item in stages):
            raise PlanningError(PLAN_INTENT_REFUSED)
        instants: dict[str, str | None] = {}
        for name in ("target_time", "belief_time", "window_start", "window_end"):
            raw = payload.get(name)
            if raw is not None:
                try:
                    canonical = _canonical_instant(raw) if isinstance(raw, str) else None
                except ValueError as exc:
                    raise PlanningError(PLAN_INTENT_REFUSED) from exc
                if canonical != raw:  # only the planner's own rendering replays; a reinterpretation does not
                    raise PlanningError(PLAN_INTENT_REFUSED)
            instants[name] = raw if isinstance(raw, str) else None
        request_scope = payload.get("scope")
        if request_scope is not None and not isinstance(request_scope, str):
            raise PlanningError(PLAN_INTENT_REFUSED)
        rebuilt: list[ReadScope] = []
        for scope in scopes:
            if not isinstance(scope, Mapping):
                raise PlanningError(PLAN_INTENT_REFUSED)
            path, scope_mode, visibilities = scope.get("path"), scope.get("mode"), scope.get("visibilities")
            if (
                not isinstance(path, str)
                or not isinstance(scope_mode, str)
                or not isinstance(visibilities, Sequence)
                or not all(isinstance(item, str) for item in visibilities)
            ):
                raise PlanningError(PLAN_INTENT_REFUSED)
            rebuilt.append(ReadScope(path, scope_mode, tuple(visibilities)))
        try:
            return cls(
                mode=mode,  # type: ignore[arg-type]
                route=route,  # type: ignore[arg-type]
                index=index,
                filters=tuple(filters),  # type: ignore[arg-type]
                expansion=expansion,
                hop_budget=hop_budget,
                rows=rows,
                scopes=tuple(rebuilt),
                stages=tuple(stages),  # type: ignore[arg-type]
                target_time=instants["target_time"],
                belief_time=instants["belief_time"],
                window_start=instants["window_start"],
                window_end=instants["window_end"],
                scope=request_scope,
                recall=recall,
                query_digest=query_digest,
            )
        except PlanningError:
            raise
        except (TypeError, ValueError) as exc:
            raise PlanningError(PLAN_INTENT_REFUSED) from exc


_INSTANTS: Mapping[str, frozenset[str]] = {
    "current_state": frozenset(),
    "historical_as_of": frozenset({"target_time"}),
    "historical_window": frozenset({"window_start", "window_end"}),
    "audit_as_of": frozenset({"target_time", "belief_time"}),
    "change": frozenset({"window_start", "window_end"}),
}

# Temporal and scope filters run before LIMIT in SQL; row_visible_recheck is defence in depth.
_FILTERS: tuple[str, ...] = ("temporal_predicate", "typed_artifact", "read_predicate", "row_visible_recheck")
PROCEDURE_APPLICABILITY = "procedure_applicability"


def _filters_for(mode: str) -> tuple[str, ...]:
    """Return ordered filters for ``mode``; ``audit_as_of`` omits live procedure applicability."""
    return _FILTERS if mode == "audit_as_of" else (*_FILTERS, PROCEDURE_APPLICABILITY)


def _canonical_instant(value: str | datetime) -> str:
    """Format an aware instant as canonical UTC ISO-8601 text."""
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    if parsed.tzinfo is None:
        raise PlanningError(PLAN_INTENT_REFUSED)
    return parsed.astimezone(UTC).isoformat()


@runtime_checkable
class Planner(Protocol):
    """Protocol for deterministic retrieval planners returning a :class:`Plan`."""

    def plan(self, intent: Intent, scopes: Sequence[ReadScope]) -> Plan: ...


@dataclass(frozen=True, slots=True)
class RuleBasedPlanner:
    """Pure, deterministic rule-based planner."""

    def plan(self, intent: Intent, scopes: Sequence[ReadScope]) -> Plan:
        """Build a :class:`Plan` from ``intent`` and authorized ``scopes``."""
        route: Route = "audit" if intent.mode == "audit_as_of" else "channels"
        wanted = _INSTANTS[intent.mode]

        def kept(name: str, value: datetime | None) -> str | None:
            return _canonical_instant(value) if name in wanted and value is not None else None

        expands = intent.mode != CHANGE_MODE
        ranks = intent.text is not None
        return Plan(
            mode=intent.mode,
            route=route,
            index=TEMPORAL_INDEX,
            filters=_filters_for(intent.mode),
            expansion=ASSOCIATION_EXPANSION if expands else "none",
            hop_budget=DEFAULT_HOP_BUDGET if expands else 0,
            rows=intent.limit,
            scopes=tuple(scopes),
            target_time=kept("target_time", intent.target_time),
            belief_time=kept("belief_time", intent.belief_time),
            window_start=kept("window_start", intent.window_start),
            window_end=kept("window_end", intent.window_end),
            scope=intent.scope,
            recall=HYBRID_RECALL if ranks else TEMPORAL_RECALL,
            query_digest=query_digest(intent.text) if ranks and intent.text is not None else None,
        )


def plan_retrieval(intent: Intent, read_set: ReadSet, *, planner: Planner | None = None) -> Plan:
    """Build a retrieval plan for ``intent`` under ``read_set``."""
    return (planner if planner is not None else RuleBasedPlanner()).plan(intent, read_scopes(read_set))


def refine_plan(prior: Plan, *, candidates: int) -> Plan:
    """Narrow a prior plan for ``refine``: disable expansion/hybrid re-ranking and bound rows to prior candidates."""
    if isinstance(candidates, bool) or not isinstance(candidates, int) or candidates < 1:
        raise PlanningError(PLAN_INTENT_REFUSED)
    return replace(
        prior,
        expansion="none",
        hop_budget=0,
        rows=candidates,
        recall=TEMPORAL_RECALL,
        query_digest=None,
    )


def query_digest(text: str) -> str:
    """Return a whitespace-normalized SHA-256 digest of query text so plans never carry caller content."""
    if not isinstance(text, str) or not text.strip():
        raise PlanningError(PLAN_INTENT_REFUSED)
    normalized = " ".join(text.split())
    if len(normalized) > MAX_QUERY_TEXT:
        raise PlanningError(PLAN_INTENT_REFUSED)
    return sha256(normalized.encode("utf-8")).hexdigest()


PlanRecorder = Callable[[Plan], None]


def record_nothing(_plan: Plan) -> None:
    """Default no-op plan recorder."""
    return None


StageObserver = Callable[[str], AbstractContextManager[None]]


def observe_nothing(_stage: str) -> AbstractContextManager[None]:
    """Default no-op stage observer."""
    return nullcontext()


__all__ = [
    "CHANGE_MODE",
    "HYBRID_RECALL",
    "MAX_QUERY_TEXT",
    "MODES",
    "PLAN_INTENT_REFUSED",
    "PROCEDURE_APPLICABILITY",
    "RECALL_MODES",
    "STAGES",
    "TEMPORAL_RECALL",
    "TEMPORAL_INDEX",
    "Intent",
    "Plan",
    "PlanMode",
    "PlanRecorder",
    "Planner",
    "PlanningError",
    "ReadScope",
    "Route",
    "RuleBasedPlanner",
    "StageObserver",
    "plan_retrieval",
    "query_digest",
    "observe_nothing",
    "read_scopes",
    "record_nothing",
    "refine_plan",
]

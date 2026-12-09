"""Composition root for the public engine: wires all 34 contract operations onto :class:`Engine`."""

from custom_memory_engine.api.entry import Engine, Handler
from custom_memory_engine.api.refine import ResultStore
from custom_memory_engine.api.runtime import DbMethods, DbTargets, ForeignKeyPrincipals, Runtime
from custom_memory_engine.engine.cost import CostStore
from custom_memory_engine.engine.hybrid import JUDGE_RELEVANCE_FLOOR, RelevanceJudge
from custom_memory_engine.engine.staleness import ClosureCache
from custom_memory_engine.profile import Profile
from custom_memory_engine.scope.audit import ConnectionScopeReads
from custom_memory_engine.semantic.contracts import Embedder
from custom_memory_engine.soundness.admission import DEFAULT_TAU_CONFIDENCE, DEFAULT_TAU_COVERAGE


def build_engine(runtime: Runtime, *, handlers: dict[str, Handler] | None = None) -> Engine:
    """A fully wired engine: caller-scoped resolver, method registry, principal check and the scope read recorder."""
    return Engine(
        resolver=DbTargets(runtime),
        methods=DbMethods(runtime),
        principals=ForeignKeyPrincipals(),
        handlers=handlers,
        scope_reads=ConnectionScopeReads(runtime.session, schema_name=runtime.schema_name),
    )


__all__ = ["build_engine"]


# --- the complete deployment wiring ---------------------------------------------------------------------

#: Operations the contract declares that no handler owns yet, each with the reason it is not wired. `wire_engine`
#: registers everything else, and `tests/test_api_wiring.py` fails if this list and reality disagree, so an operation
#: cannot quietly stay unwired after its task lands.
#: Empty: every operation in the contract now has a handler. The dict stays as the *place* a future gap is declared,
#: and `tests/test_api_wiring.py` fails if it ever disagrees with reality in either direction.
UNWIRED_OPERATIONS: dict[str, str] = {}


def wire_engine(
    runtime: Runtime,
    *,
    profile: Profile | None = None,
    tau_confidence: float = DEFAULT_TAU_CONFIDENCE,
    tau_coverage: float = DEFAULT_TAU_COVERAGE,
    embedder: Embedder | None = None,
    judge: RelevanceJudge | None = None,
    judge_floor: float = JUDGE_RELEVANCE_FLOOR,
    results: ResultStore | None = None,
    costs: CostStore | None = None,
    closure_cache: ClosureCache | None = None,
    enqueue_extraction: bool = False,
) -> Engine:
    """Build the engine and register **every** handler that exists.

    Before this function a deployment had to call six ``register_*`` functions by hand, in the right order, with the
    right profile — and forgetting one produced a live service where an operation answers ``forbidden``, which reads
    exactly like a permission bug. Wiring is now one call, and :data:`UNWIRED_OPERATIONS` is the explicit, testable
    statement of what is missing.
    """
    from custom_memory_engine.api.delete_handlers import register_delete_handlers
    from custom_memory_engine.api.export_handlers import register_export_handlers
    from custom_memory_engine.api.handlers import Handlers, register_structure_handlers
    from custom_memory_engine.api.infer_handlers import register_infer_handlers
    from custom_memory_engine.api.ingest_handlers import register_ingest_handlers
    from custom_memory_engine.api.lifecycle_handlers import register_lifecycle_handlers
    from custom_memory_engine.api.maintain_handlers import register_maintain_handlers
    from custom_memory_engine.api.outcome_handlers import register_outcome_handlers
    from custom_memory_engine.api.read_handlers import register_read_handlers

    engine = build_engine(runtime)
    structure: Handlers = register_structure_handlers(engine, runtime)
    register_ingest_handlers(engine, runtime, profile, embedder=embedder, enqueue_extraction=enqueue_extraction)
    # `results`/`costs` are the two pieces of read state that live *between* calls: a `refine` resolves a handle a
    # previous `query` issued, and `cost` reports earlier queries. A deployment that wires a fresh engine per request
    # (the host does) must pass process-lived stores, or every `refine` is `forbidden` and every report empty.
    register_read_handlers(
        engine,
        runtime,
        embedder=embedder,
        judge=judge,
        judge_floor=judge_floor,
        results=results,
        costs=costs,
        closure_cache=closure_cache,
    )
    register_infer_handlers(engine, runtime, tau_confidence=tau_confidence, tau_coverage=tau_coverage, profile=profile)
    register_delete_handlers(engine, runtime)
    register_maintain_handlers(engine, runtime, profile)
    register_outcome_handlers(engine, runtime)
    register_lifecycle_handlers(engine, structure, profile)
    register_export_handlers(engine, runtime)
    return engine


__all__ = ["UNWIRED_OPERATIONS", "build_engine", "wire_engine"]

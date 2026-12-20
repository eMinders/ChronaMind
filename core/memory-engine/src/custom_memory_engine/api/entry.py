"""The public API entry point (``API_V2.md``).

``api.contract`` enumerates the 35 operations as data. This module is the one runtime door to them. Without it each
operation would re-implement authorisation, or none would. For every call it, in this order and before any resolver
or handler runs a statement:

1. builds the caller from an authenticated :class:`Credential` only (tier and ``admin`` are never request arguments);
2. calls :func:`api.contract.authorize`, so an unknown or unpermitted operation is ``forbidden`` and nothing else
   happens;
3. rejects unknown and reserved argument names;
4. enforces **every condition code** the operation declares (:data:`CONDITION_CHECKS`);
5. dispatches to the handler registered for the operation (handlers are wired as their owning tasks land);
6. maps every failure to the static error contract of ``API_V2.md`` section 1.1.

**Errors are static.**:class:`EntryError` carries a ``code`` from the contract and an optional static ``detail``;
its string form is the code only. It never contains an identifier, a path, a scope or content. ``forbidden`` is
the single answer for an absent target and an unreadable one (``THREAT_MODEL.md`` T-11, T-18), and an opaque
provenance handle is answered exactly like an unknown id without a lookup.

``internal_error`` is the seventh code of ``API_V2.md`` section 1.1: the last resort for a failure
that is none of the six above (a bug or an unexpected driver error), reported without its message. It is returned
only by :meth:`Engine.call`, never by an operation's own logic, which is why section 3 does not list it per
operation. It is named here so that such a failure is neither swallowed nor allowed to leak.

HTTP transport is out of scope.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

import structlog
from psycopg.errors import DeadlockDetected, InsufficientPrivilege, ProgramLimitExceeded, SerializationFailure

from custom_memory_engine.api.contract import (
    BY_NAME,
    OPERATIONS,
    ContractError,
    Operation,
    Tier,
    authorize,
)
from custom_memory_engine.api.refine import ResultSnapshot, ResultStore
from custom_memory_engine.deletion.closure import DeletionPolicyError
from custom_memory_engine.engine.channels import opens_contradiction
from custom_memory_engine.engine.cost import CostStore
from custom_memory_engine.engine.cost_accounting import CostEvent
from custom_memory_engine.engine.export import ExportError, ExportManifest, ExportPayload, parse_selectors
from custom_memory_engine.model.association import ASSOCIATION_TYPES
from custom_memory_engine.model.axes import LIFECYCLES, Lifecycle
from custom_memory_engine.scope.access import ReadSet, authorize_write, covers, narrow_read_set, row_visible
from custom_memory_engine.scope.paths import ScopeError, parse_scope
from custom_memory_engine.scope.provenance import is_opaque_reference

logger = structlog.get_logger(__name__)

INTERNAL_ERROR = "internal_error"
# Names a request must never use to try to set who the caller is. (`grant_access` has a legitimate input called
# `principal` - the grantee - so that name is validated like any other input instead.)
RESERVED_ARGUMENTS = frozenset({"tier", "admin", "user_id", "caller", "ctx", "credential", "read_set"})
#: Argument names that name an existing artifact, association, entity or grant (single id each).
SINGLE_TARGETS = (
    "artifact_id",
    "association_id",
    "from",
    "to",
    "entity_a",
    "entity_b",
    "subject_entity",
    "procedure_id",
    # a lift's ground is an artifact the caller must be able to read, and it is resolved like every other
    # single target, so an unreadable ground is `forbidden` before the handler runs and is indistinguishable from an
    # absent one.
    "evidence_artifact_id",
)
#: `result_id` names a prior **result**, not an artifact: it has no row, so it is resolved by the
#::class:`~custom_memory_engine.api.refine.ResultStore` and never by the artifact resolver.
RESULT_TARGETS = ("result_id",)
#: Target inputs a caller may omit: `assert`'s `subject_entity` names the entity a claim is about, and a claim about
#: no entity is the v1 shape (`subject_key='self'`), so absence is legal and is not a `target_required` fault.
OPTIONAL_TARGETS = frozenset({"subject_entity"})
EVIDENCE_ARGUMENTS = ("evidence", "counter_evidence")

type Origin = Literal["tier_b", "tier_c"]


class EntryError(Exception):
    """A failure with a static ``code`` (and optional static ``detail``). ``str`` is the code, nothing else."""

    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail

    def __repr__(self) -> str:
        return f"EntryError({self.code!r})"


# --- the caller ----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Credential:
    """What the transport's authenticator established. The only source of tier and admin role."""

    principal: str
    tier: Tier
    admin: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.principal, str) or not self.principal.strip():
            raise EntryError("validation_error", "principal_required")
        if self.tier not in ("B", "C"):
            raise EntryError("validation_error", "tier_invalid")
        if not isinstance(self.admin, bool):
            raise EntryError("validation_error", "admin_flag_invalid")


@dataclass(frozen=True, slots=True)
class CallerContext:
    """The authenticated caller and its resolved access. Built from a :class:`Credential`, never from a request."""

    principal: str
    tier: Tier
    admin: bool
    write_scope: str
    read_set: ReadSet
    expected_deletion_epoch: int | None = None
    expected_verification_blocks: tuple[int, int] | None = None
    # Only a trusted in-process adapter can attach usage. The transport constructs a fresh context.
    cognition_events: tuple[CostEvent, ...] = ()
    verification_family_limit: int | None = None
    # Trusted scheduler's ordered week and outcome digest, re-derived inside the verification transaction.
    expected_block_history: str | None = None

    def __post_init__(self) -> None:
        history = self.expected_block_history
        if history is not None and (not isinstance(history, str) or not re.fullmatch(r"[0-9a-f]{64}", history)):
            raise EntryError("validation_error", "invalid_block_history")
        limit = self.verification_family_limit
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 1_000_000):
            raise EntryError("validation_error", "invalid_verification_family_limit")
        blocks = self.expected_verification_blocks
        if blocks is not None and not (
            isinstance(blocks, tuple)
            and len(blocks) == 2
            and all(type(n) is int for n in blocks)
            and 0 <= blocks[1] <= blocks[0] <= 1_000_000
            and blocks[0] > 0
        ):
            raise EntryError("validation_error", "invalid_verification_blocks")
        if self.cognition_events and (
            self.tier != "B"
            or not isinstance(self.cognition_events, tuple)
            or len(self.cognition_events) > 128
            or not all(isinstance(event, CostEvent) for event in self.cognition_events)
        ):
            raise EntryError("validation_error", "invalid_cognition_events")
        epoch = self.expected_deletion_epoch
        if epoch is not None and (type(epoch) is not int or not 0 <= epoch <= 2**63 - 1):
            raise EntryError("validation_error", "invalid_expected_deletion_epoch")

    @classmethod
    def from_credential(cls, credential: Credential, *, write_scope: str, read_set: ReadSet) -> CallerContext:
        try:
            parse_scope(write_scope)
        except ScopeError:
            raise EntryError("validation_error", "write_scope_invalid") from None
        # `admin` is a role within Tier C: it is ignored for Tier B (API_V2.md section 3).
        return cls(
            credential.principal, credential.tier, credential.admin and credential.tier == "C", write_scope, read_set
        )


# --- collaborators the entry point needs (all injected, so tests drive every branch) --------------------


@dataclass(frozen=True, slots=True)
class TargetInfo:
    """What the entry point needs to know about an existing target to authorise a call on it."""

    scope_path: str
    visibility: str
    lifecycle: Lifecycle | None = None
    lineage_owner: str | None = None  # the principal whose method/assertion produced it
    lineage_tier: Tier | None = None  # and the tier it acted as: the same principal acts as B and as C


class TargetResolver(Protocol):
    async def resolve(self, ctx: CallerContext, ids: Sequence[str]) -> Mapping[str, TargetInfo]:
        """Return info for the ids ``ctx`` can read. Absent and unreadable ids are both simply missing.

        The caller is passed so the lookup runs under that caller's row-level security: whether an id is absent or
        merely unreadable is then not even known to the engine, let alone distinguishable (T-11, T-18).
        """
        ...


class MethodRegistry(Protocol):
    async def is_registered(self, ctx: CallerContext, method: Mapping[str, object]) -> bool: ...


class PrincipalRegistry(Protocol):
    """Whether a grantee handle names a real user (``THREAT_MODEL.md`` T-30).

    ``grant_access`` takes a handle obtained out of band. Without this collaborator an unknown handle and a known one
    would be distinguishable (one is ``forbidden``, the other succeeds), which tells a namespace owner whether a user
    id exists.
    """

    async def exists(self, principal: str) -> bool: ...


class ScopeReadRecorder(Protocol):
    """Records a read that reached outside the caller's namespace (``ARCHITECTURE_V2.md`` section 5 rule 6).

    It receives the principal and the scope paths the call actually resolved outside that namespace. It never
    receives content: what it may write is ``scope.audit.record_scope_read``'s decision, and its ``scope_read``
    detail carries counts only.
    """

    async def record(self, principal: str, cross_scope_paths: Sequence[str]) -> None: ...


@dataclass(frozen=True, slots=True)
class Call:
    """What a handler receives: an already authorised, already validated call."""

    ctx: CallerContext
    operation: Operation
    arguments: Mapping[str, object]
    contradiction_origin: Origin | None = None
    opens_contradiction: bool = False
    targets: Mapping[str, TargetInfo] = field(default_factory=dict)
    #: The prior result a `refine` drills into, resolved from its handle by `targets_readable` before dispatch.
    result: ResultSnapshot | None = None


type Handler = Callable[[Call], Awaitable[object]]
type Check = Callable[["Engine", CallerContext, Operation, dict[str, object], dict[str, object]], Awaitable[None]]


def _within_callers_namespace(principal: str, scope_path: str) -> bool:
    """Whether ``scope_path`` lies in the caller's own ``/u/<principal>/`` namespace.

    A malformed principal or path is treated as *not* ours, so it is recorded rather than silently skipped: the
    audit must over-report a doubtful read, never under-report one.
    """
    try:
        return parse_scope(scope_path).is_within(parse_scope("/u/" + principal + "/"))
    except ScopeError:
        return False


def _covering_cross_paths(read_set: ReadSet, scope_path: str, visibility: str) -> set[str]:
    """Read-set entry paths that admit a row at ``scope_path`` (``project`` or ``shared`` only).

    Reporting the covering selector rather than every artifact's own nested scope keeps the audit bounded by the read
    set itself (at most ``MAX_READ_SCOPE_PREFIXES``), the same shape the export manifest records.
    """
    return {entry.path for entry in read_set.entries if row_visible(ReadSet((entry,), ()), scope_path, visibility)}


def _effective_export_paths(ctx: CallerContext, arguments: Mapping[str, object] | None) -> set[str]:
    """The scope paths this export call's selectors actually narrowed its read set to.

    A replay returns the saved manifest's ``scope_paths`` from an earlier call, so those cannot stand in for this
    call's selection: only the selectors requested now, intersected with the caller's current read set, were read.
    """
    try:
        selectors = parse_selectors((arguments or {}).get("selectors"))
    except ExportError:
        return set()
    return {entry.path for entry in narrow_read_set(ctx.read_set, selectors).entries}


# --- condition checks ----------------------------------------------------------------------------------


def _fail(operation: Operation, code: str, detail: str | None = None) -> EntryError:
    """Build an error whose code is allowed for ``operation``; otherwise it degrades to ``validation_error``."""
    return EntryError(code if code in operation.errors else "validation_error", detail)


def _evidence_argument(operation: Operation) -> str | None:
    return next((name for name in EVIDENCE_ARGUMENTS if name in operation.inputs), None)


async def _evidence_required(
    _engine: Engine, _ctx: CallerContext, op: Operation, args: dict[str, object], _state: dict[str, object]
) -> None:
    name = _evidence_argument(op)
    value = args.get(name) if name else None
    if not isinstance(value, Sequence) or isinstance(value, str | bytes) or len(value) == 0:
        raise _fail(op, "validation_error", "evidence_required")


def _scope_argument(ctx: CallerContext, op: Operation, args: dict[str, object]) -> object:
    if op.name == "delete":  # `scope` there is memory|topic|all, not a path; the deletion acts in the caller's scope
        return ctx.write_scope
    for name in ("scope", "parent"):
        if name in op.inputs:
            return args.get(name)
    return ctx.write_scope


async def _scope_writable(
    _engine: Engine, ctx: CallerContext, op: Operation, args: dict[str, object], _state: dict[str, object]
) -> None:
    target = _scope_argument(ctx, op, args)
    if target is None:
        raise _fail(op, "validation_error", "scope_required")
    raw_visibility = args.get("visibility")
    visibility = "private" if raw_visibility is None else raw_visibility
    if visibility not in ("private", "project", "shared"):
        raise _fail(op, "validation_error", "visibility_invalid")
    try:
        authorize_write(ctx.principal, target, visibility)
    except ScopeError:
        raise _fail(op, "forbidden") from None


async def _namespace_owner_only(
    engine: Engine, ctx: CallerContext, op: Operation, args: dict[str, object], state: dict[str, object]
) -> None:
    if "target_scope" in op.inputs:
        destination = args.get("target_scope")
        if not isinstance(destination, str):
            raise _fail(op, "validation_error", "target_scope_required")
        _require_owned_scope(ctx, op, destination)
    target = args.get("scope", args.get("parent"))
    if target is None and "grant_id" in args:
        info = (await engine.resolve_targets(ctx, [str(args["grant_id"])], state)).get(str(args["grant_id"]))
        target = info.scope_path if info is not None else None
        if info is None:
            raise _fail(op, "forbidden")
    if target is None and "artifact_id" in args:
        raw_id = args["artifact_id"]
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise _fail(op, "validation_error", "artifact_id_invalid")
        info = (await engine.resolve_targets(ctx, [raw_id], state)).get(raw_id)
        if info is None:
            raise _fail(op, "forbidden")
        target = info.scope_path
    if target is None:
        raise _fail(op, "validation_error", "scope_required")
    _require_owned_scope(ctx, op, target)


def _require_owned_scope(ctx: CallerContext, op: Operation, target: object) -> None:
    # A malformed target is a grammar fault, not an authorisation decision: `API_V2.md` 4.10 separates
    # `validation_error` (the grammar of section 6) from `forbidden` (outside the caller's namespace). Answering
    # `forbidden` for an unparseable path would tell a caller its input was well formed.
    if isinstance(target, str):
        try:
            parse_scope(target)
        except ScopeError:
            raise _fail(op, "validation_error", "scope_invalid") from None
    try:
        authorize_write(ctx.principal, target, "private")
    except ScopeError:
        raise _fail(op, "forbidden") from None


async def _registered_method(
    engine: Engine, ctx: CallerContext, op: Operation, args: dict[str, object], _state: dict[str, object]
) -> None:
    method = args.get("method")
    if not isinstance(method, Mapping):
        raise _fail(op, "validation_error", "method_required")
    if not await engine.methods.is_registered(ctx, method):
        raise _fail(op, "rejected", "method_not_registered")


def _target_ids(op: Operation, args: dict[str, object]) -> list[str]:
    ids: list[str] = []
    for name in SINGLE_TARGETS:
        if name in op.inputs:
            if name in OPTIONAL_TARGETS and name not in args:
                continue
            value = args.get(name)
            if not isinstance(value, str) or not value:
                raise _fail(op, "validation_error", "target_required")
            ids.append(value)
    if "sources" in op.inputs:
        sources = args.get("sources")
        if not isinstance(sources, Sequence) or isinstance(sources, str | bytes):
            raise _fail(op, "validation_error", "sources_required")
        if not all(isinstance(s, str) and s for s in sources):
            raise _fail(op, "validation_error", "target_required")
        ids.extend(sources)
    return ids


def _result_id(op: Operation, args: dict[str, object]) -> str | None:
    """The result handle ``op`` names, if it names one: present, non-empty text (never resolved as an artifact)."""
    if not any(name in op.inputs for name in RESULT_TARGETS):
        return None
    value = args.get("result_id")
    if not isinstance(value, str) or not value:
        raise _fail(op, "validation_error", "target_required")
    return value


async def _targets_readable(
    engine: Engine, ctx: CallerContext, op: Operation, args: dict[str, object], state: dict[str, object]
) -> None:
    # A result handle is the one target that is not a row: it is resolved from the result store, and the snapshot it
    # yields carries the read set, the intent and the candidate set the drill-down is confined to.
    # Unknown, foreign and expired are one failed lookup and one answer (`forbidden`, T-11).
    result_id = _result_id(op, args)
    if result_id is not None:
        snapshot = engine.resolve_result(ctx, result_id)
        # A drill-down may run only while the caller still holds the read set the result was produced under, so a
        # credential that has narrowed since is refused instead of silently reading less.
        if snapshot is None or not covers(ctx.read_set, snapshot.read_set):
            raise _fail(op, "forbidden")
        state["result"] = snapshot
    ids = _target_ids(op, args)
    if not ids:
        return
    # An opaque provenance handle is never an identifier: answer exactly like an unknown id, with no lookup.
    if any(is_opaque_reference(i) for i in ids):
        raise _fail(op, "forbidden")
    found = await engine.resolve_targets(ctx, ids, state)
    for target in ids:
        info = found.get(target)
        if info is None or not row_visible(ctx.read_set, info.scope_path, info.visibility):
            raise _fail(op, "forbidden")  # absent and unreadable are indistinguishable


async def _own_lineage_only(
    engine: Engine, ctx: CallerContext, op: Operation, args: dict[str, object], state: dict[str, object]
) -> None:
    ids = _target_ids(op, args)
    found = await engine.resolve_targets(ctx, ids, state)
    for target in ids:
        info = found.get(target)
        # the same principal acts as Tier B and as Tier C, and each may touch only what it produced in that role
        if info is None or info.lineage_owner != ctx.principal or info.lineage_tier != ctx.tier:
            raise _fail(op, "forbidden")


async def _grounded_endpoint_protected(
    engine: Engine, ctx: CallerContext, op: Operation, args: dict[str, object], state: dict[str, object]
) -> None:
    """A Tier B `contradicts` edge is stored with no channel effect (V2-D48 C-P4); it can never demote a fact."""
    edge_type = args.get("type")
    if edge_type not in ASSOCIATION_TYPES:
        raise _fail(op, "validation_error", "association_type_invalid")
    origin: Origin = "tier_b" if ctx.tier == "B" else "tier_c"
    state["contradiction_origin"] = origin
    if edge_type != "contradicts":
        state["opens_contradiction"] = False
        return
    ids = [str(args["from"]), str(args["to"])]
    found = await engine.resolve_targets(ctx, ids, state)
    lifecycles = tuple(found[i].lifecycle for i in ids if i in found and found[i].lifecycle in LIFECYCLES)
    state["opens_contradiction"] = len(lifecycles) == 2 and opens_contradiction(origin, lifecycles)  # type: ignore[arg-type]


async def _grant_principal(
    engine: Engine, _ctx: CallerContext, op: Operation, args: dict[str, object], _state: dict[str, object]
) -> None:
    """T-30: an unknown grant principal is refused exactly like any other refusal for this operation."""
    principal = args.get("principal")
    if not isinstance(principal, str) or not principal.strip():
        raise _fail(op, "validation_error", "principal_required")
    if not await engine.principal_exists(principal):
        raise _fail(op, "forbidden")


#: Every condition code of ``api.contract.Condition`` has exactly one enforcing check here.
CONDITION_CHECKS: dict[str, Check] = {
    "evidence_required": _evidence_required,
    "scope_writable": _scope_writable,
    "namespace_owner_only": _namespace_owner_only,
    "registered_method": _registered_method,
    "targets_readable": _targets_readable,
    "own_lineage_only": _own_lineage_only,
    "grounded_endpoint_protected": _grounded_endpoint_protected,
}
#: Cheap, argument-only checks first; checks that read the database last.
CONDITION_ORDER = (
    "evidence_required",
    "scope_writable",
    "namespace_owner_only",
    "registered_method",
    "targets_readable",
    "own_lineage_only",
    "grounded_endpoint_protected",
)


# --- the engine ----------------------------------------------------------------------------------------


class Engine:
    """The single callable surface. ``await engine.call(ctx, "assert", {...})``."""

    def __init__(
        self,
        *,
        resolver: TargetResolver,
        methods: MethodRegistry,
        principals: PrincipalRegistry | None = None,
        handlers: Mapping[str, Handler] | None = None,
        scope_reads: ScopeReadRecorder | None = None,
        results: ResultStore | None = None,
        costs: CostStore | None = None,
    ) -> None:
        self.resolver = resolver
        self.methods = methods
        self.principals = principals
        self.scope_reads = scope_reads
        #: The process-local handle map `query` issues into and `refine` resolves from. It lives on
        #: the engine because the entry point is what turns a `result_id` into the snapshot a handler may act on.
        self.results = results if results is not None else ResultStore()
        #: The process-local cost store `query`/`refine` record into and `cost` reports from.
        self.costs = costs if costs is not None else CostStore()
        self._handlers: dict[str, Handler] = {}
        for name, handler in (handlers or {}).items():
            self.register(name, handler)

    def register(self, name: str, handler: Handler) -> None:
        """Wire the handler of one operation. Only operations of ``API_V2.md`` can be wired."""
        if name not in BY_NAME:
            raise EntryError("forbidden", "unknown_operation")
        self._handlers[name] = handler

    def unwired_operations(self) -> tuple[str, ...]:
        """Operations in the contract that have no handler yet. Calling one is ``forbidden`` (fail closed)."""
        return tuple(op.name for op in OPERATIONS if op.name not in self._handlers)

    async def resolve_targets(
        self, ctx: CallerContext, ids: Sequence[str], state: dict[str, object]
    ) -> Mapping[str, TargetInfo]:
        """Resolve target ids once per call and cache them in the call's state."""
        cache = state.setdefault("targets", {})
        assert isinstance(cache, dict)
        missing = [i for i in dict.fromkeys(ids) if i not in cache]
        if missing:
            cache.update(await self.resolver.resolve(ctx, missing))
        return {i: cache[i] for i in ids if i in cache}

    async def principal_exists(self, principal: str) -> bool:
        """T-30. With no registry wired nothing can be granted, which is the fail-closed answer."""
        if self.principals is None:
            return False
        return await self.principals.exists(principal)

    def resolve_result(self, ctx: CallerContext, result_id: str) -> ResultSnapshot | None:
        """The prior result ``result_id`` names *for this caller*, or ``None`` when it names nothing usable.

        Unknown, another principal's and expired are deliberately one answer (``T-11``): the store cannot tell them
        apart and neither can the caller.
        """
        return self.results.resolve(ctx.principal, result_id)

    async def _record_scope_read(
        self,
        ctx: CallerContext,
        spec: Operation,
        targets: Mapping[str, TargetInfo],
        result: object = None,
        arguments: Mapping[str, object] | None = None,
    ) -> None:
        """``ARCHITECTURE_V2.md`` section 5 rule 6: log a read that reached outside the caller's own namespace.

        The read set is what the call actually resolved, not what it may have asked for: only a target or result item
        the engine returned can have been read. A read confined to the caller's namespace records nothing. With no
        recorder wired (a unit test, or a deployment with no audit sink) this is a no-op, never a silent pass: the
        *recorder* is what decides, and `scope.audit.record_scope_read` is the one that writes.
        """
        if self.scope_reads is None:
            return
        cross: set[str] = {
            info.scope_path
            for info in targets.values()
            if not _within_callers_namespace(ctx.principal, info.scope_path)
        }
        if result is not None:
            for channel_name in ("facts", "hypotheses", "procedures", "conflicts", "audit"):
                items = getattr(result, channel_name, ())
                if not isinstance(items, Sequence) or isinstance(items, str | bytes):
                    continue
                for item in items:
                    scope_path = getattr(item, "scope_path", None)
                    if isinstance(scope_path, str) and not _within_callers_namespace(ctx.principal, scope_path):
                        cross.add(scope_path)
            if isinstance(result, ExportPayload):
                if result.artifact_ids:
                    resolved = await self.resolver.resolve(ctx, result.artifact_ids)
                    for info in resolved.values():
                        if _within_callers_namespace(ctx.principal, info.scope_path):
                            continue
                        covering = _covering_cross_paths(ctx.read_set, info.scope_path, info.visibility)
                        # A valid serve only returns ids its read set covers. If a resolver reports a foreign row
                        # no entry covers, report its own scope so the audit never under-reports; an anomalous set
                        # still fails closed on the recorder's bound.
                        cross.update(covering or {info.scope_path})
            elif isinstance(result, ExportManifest):
                # A replay returns the saved manifest's selector paths, possibly from an earlier broader request.
                # Audit this call's effective selection: only paths its current read set narrowed selectors to.
                for scope_path in _effective_export_paths(ctx, arguments):
                    if not _within_callers_namespace(ctx.principal, scope_path):
                        cross.add(scope_path)
        if not cross:
            return
        await self.scope_reads.record(ctx.principal, tuple(sorted(cross)))

    async def call(self, ctx: CallerContext, operation: str, arguments: Mapping[str, object] | None = None) -> object:
        # 1. Authorisation first: nothing below runs for an unknown or unpermitted operation.
        try:
            spec = authorize(operation, ctx.tier, admin=ctx.admin)
        except ContractError:
            raise EntryError("forbidden") from None
        args = dict(arguments or {})

        # 2. Argument names: the contract's inputs only, and never an attempt to set the caller.
        if RESERVED_ARGUMENTS & args.keys():
            raise _fail(spec, "validation_error", "reserved_argument")
        if not args.keys() <= set(spec.inputs):
            raise _fail(spec, "validation_error", "unknown_argument")

        # 3. Conditions.
        state: dict[str, object] = {}
        try:
            for condition in CONDITION_ORDER:
                if condition in spec.conditions:
                    await CONDITION_CHECKS[condition](self, ctx, spec, args, state)
            # T-30: naming a grantee must not reveal whether that user exists.
            if "principal" in spec.inputs:
                await _grant_principal(self, ctx, spec, args, state)

            # 4. Dispatch.
            handler = self._handlers.get(spec.name)
            if handler is None:
                raise EntryError("forbidden", "operation_not_wired")
            call = Call(
                ctx,
                spec,
                args,
                state.get("contradiction_origin"),  # type: ignore[arg-type]
                bool(state.get("opens_contradiction", False)),
                dict(state.get("targets", {})),  # type: ignore[call-overload]
                state.get("result"),  # type: ignore[arg-type]
            )
            result = await handler(call)
            # 5. Rule 6: a read that left the caller's namespace leaves one content-free `scope_read` row. It runs
            # after the handler so a refused read records nothing, and a failure to record fails the call closed.
            await self._record_scope_read(ctx, spec, call.targets, result, args)
            return result
        except EntryError as error:
            raise self._contract_error(spec, error) from None
        except Exception as error:
            raise self._map(spec, error) from None

    # --- error mapping ---------------------------------------------------------------------------------

    @staticmethod
    def _contract_error(spec: Operation, error: EntryError) -> EntryError:
        if error.code in spec.errors or error.code == INTERNAL_ERROR:
            return EntryError(error.code, error.detail)
        return EntryError("validation_error", error.detail)

    @staticmethod
    def _map(spec: Operation, error: Exception) -> EntryError:
        """Translate any other exception to a static code. The exception's message is never carried."""
        if (
            isinstance(error, DeletionPolicyError)
            and spec.name in {"infer", "verify", "refute"}
            and error.code
            in {
                "stale_deletion_epoch",
                "epoch_fence_read_committed_required",
            }
        ):
            return EntryError("rejected" if spec.name == "infer" else "precondition_failed", error.code)
        if isinstance(error, InsufficientPrivilege | ContractError):
            return EntryError("forbidden")
        if isinstance(error, SerializationFailure | DeadlockDetected) and "retryable_conflict" in spec.errors:
            return EntryError("retryable_conflict")
        if isinstance(error, ProgramLimitExceeded) and "resource_limit" in spec.errors:
            return EntryError("resource_limit")  # e.g. the association degree cap
        code = getattr(error, "code", None)
        if isinstance(error, ScopeError) and code == "forbidden":
            return EntryError("forbidden")
        if isinstance(error, ValueError) and isinstance(code, str) and code.replace("_", "").isalnum():
            return EntryError("validation_error", code)  # our own modules' static codes
        # content-free on purpose: the type only, never the message, arguments or traceback (log channel 7)
        logger.error("api_call_failed", operation=spec.name, error_type=type(error).__name__)
        return EntryError(INTERNAL_ERROR)


__all__ = [
    "CONDITION_CHECKS",
    "CONDITION_ORDER",
    "INTERNAL_ERROR",
    "RESERVED_ARGUMENTS",
    "Call",
    "CallerContext",
    "Credential",
    "Engine",
    "EntryError",
    "Handler",
    "MethodRegistry",
    "PrincipalRegistry",
    "ScopeReadRecorder",
    "TargetInfo",
    "TargetResolver",
]

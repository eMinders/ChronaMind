"""The minimal ``infer`` handler (C-021 minimal; V2-D66, issue #158).

Same contract as :mod:`api.ingest_handlers`: reached only through :meth:`api.entry.Engine.call`, run as the caller
under the restricted role. The entry point has already enforced the operation's conditions before this runs: Tier B
only, ``scope_writable``, ``registered_method`` (the ``METHOD`` registry, ``I3``) and ``targets_readable`` (every
source is in the caller's read set; absent and unreadable answer the same ``forbidden``).

``infer`` stores an ``abstraction`` as an ``inferred`` hypothesis (``API_V2.md`` 4.4). Admission is the **soundness
policy**, :func:`engine.admission.assess_soundness`, and only its *creation* verdict decides here: ``V2-D40`` places
the finite-sample bound on verification and on rendering in ``facts``, never on creation, because a candidate must be
stored to be tested on held-out data. A failed structural check (no source, unregistered method, an empty ledger) is
a recorded :class:`Rejected`, never an exception. The assessment is recorded either way, content-free.

The ledger is derived, never taken from the request (``I15``, ``V2-D114``):
:func:`engine.abstraction_ledger.derive_ledger` computes ``(s, k, u, o)`` from the named sources, and an underivable
or contradictory ledger is a recorded :class:`Rejected`. A caller-supplied ``ledger`` is optional and only checked:
it must be well formed and balance (``validation_error``), and one that differs from the derived counts is
``Rejected("ledger_mismatch")``.

What the database adds, at commit (migrations 5, 10, 14): the ``persona`` layer derives ``kind='abstraction'`` and
``lifecycle='inferred'``; an inferred row must carry a derivation row and its registered method; an abstraction must
carry its ledger (``I15``), which the insert trigger creates at zero and this handler then fills with the derived one.

Under a profile with ``retention.promote_to_durable``, each ``session`` source of the new abstraction is promoted to
``durable`` and the promotion is recorded (``V2-D70``): durable knowledge must not rest on sources that expire.

Not here (W5, full ``C-021``): the statistical verifier, dependence correction, ``verify``/``refute``. The optional
``predicate`` accepts the bounded UM-010 facet vocabulary. ``refutation_attempts`` and ``negative_control_clean``
are never caller inputs: on success they are what :func:`engine.refutation.run_refutation_probes` measured. On refusal
 (the ledger could not be derived) no probe runs, so the recorded assessment carries ``0`` and ``False``, which
keeps it conservative. ``tau_confidence``/``tau_coverage`` have no defaults (``V2-D30`` is open): whoever wires the
handler states them.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from time import monotonic_ns
from uuid import uuid4

from psycopg import AsyncConnection, sql
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from custom_memory_engine.api.entry import Call, Engine, EntryError, Handler
from custom_memory_engine.api.facet_predicate import FacetPredicate
from custom_memory_engine.api.protected_attributes import ProtectedAttributeError, require_allowed
from custom_memory_engine.api.relation_predicate import RelationPredicate
from custom_memory_engine.api.runtime import Receipt, Rejected, Runtime, new_id, now, remember, replayed
from custom_memory_engine.deletion.closure import guard_verification_commit
from custom_memory_engine.engine.abstraction_ledger import LedgerError, derive_ledger
from custom_memory_engine.engine.admission import (
    AdmissionError,
    LedgerCounts,
    MethodRef,
    SoundnessCandidate,
    assess_soundness,
    record_soundness_assessment,
)
from custom_memory_engine.engine.cost_accounting import CostEvent, CostLedger
from custom_memory_engine.engine.expiry import expiry_instant
from custom_memory_engine.engine.facet_ledger import derive_facet_ledger
from custom_memory_engine.engine.facet_policy import HALF_LIFE_DAYS
from custom_memory_engine.engine.refutation import run_refutation_probes
from custom_memory_engine.engine.relation_ledger import derive_relation_ledger
from custom_memory_engine.engine.staleness import compute_closure
from custom_memory_engine.engine.transactions import CandidateVersionInput, DerivationInput, commit_initial_version
from custom_memory_engine.model.axes import Retention
from custom_memory_engine.profile import Profile
from custom_memory_engine.scope.paths import ScopeError, parse_scope
from custom_memory_engine.security.audit_guard import content_free_details
from custom_memory_engine.soundness.admission import DEFAULT_TAU_CONFIDENCE, DEFAULT_TAU_COVERAGE

_STATEMENT_LIMIT = 20_000
_MAX_SOURCES = 256
_LEDGER_FIELDS = ("support", "counter", "undetermined", "opportunity")


def _text(value: object, field: str, *, limit: int = 512) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise EntryError("validation_error", f"{field}_required")
    return value


def _method(raw: object) -> MethodRef:
    """The registered method reference; the entry point has already checked that it is in the registry."""
    if not isinstance(raw, Mapping):
        raise EntryError("validation_error", "method_required")
    return MethodRef(
        _text(raw.get("id"), "method_id", limit=256),
        _text(raw.get("version"), "method_version", limit=256),
        _text(raw.get("params_hash"), "method_params_hash", limit=256),
    )


def _ledger(raw: object) -> LedgerCounts | None:
    """The optional caller-supplied opportunity ledger ``{support, counter, undetermined, opportunity}``.

    The engine derives ``(s, k, u)`` from readable database evidence via
    :func:`engine.abstraction_ledger.derive_ledger` whether or not one is given. When present, the payload must be well
    formed and balance, and :meth:`InferHandlers.infer` refuses it as ``ledger_mismatch`` unless it equals the derived
    counts.
    """
    if raw is None:
        return None
    if not isinstance(raw, Mapping) or any(name not in raw for name in _LEDGER_FIELDS):
        raise EntryError("validation_error", "ledger_incomplete")
    try:
        counts = LedgerCounts(raw["support"], raw["counter"], raw["undetermined"])  # type: ignore[arg-type]
    except AdmissionError:
        raise EntryError("validation_error", "ledger_counts_invalid") from None
    opportunity = raw["opportunity"]
    if isinstance(opportunity, bool) or opportunity != counts.opportunity:
        raise EntryError("validation_error", "ledger_unbalanced")
    return counts


def _sources(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, Sequence) or isinstance(raw, str | bytes):
        raise EntryError("validation_error", "sources_required")
    if len(raw) > _MAX_SOURCES:
        raise EntryError("validation_error", "too_many_sources")
    # duplicates name one derivation edge; order is kept for a stable record
    return tuple(dict.fromkeys(_text(item, "source", limit=256) for item in raw))


class InferHandlers:
    """The ``infer`` handler, bound to one :class:`Runtime` and to stated soundness thresholds."""

    def __init__(
        self,
        runtime: Runtime,
        *,
        tau_confidence: float = DEFAULT_TAU_CONFIDENCE,
        tau_coverage: float = DEFAULT_TAU_COVERAGE,
        profile: Profile | None = None,
    ) -> None:
        self.runtime = runtime
        self.tau_confidence = tau_confidence
        self.tau_coverage = tau_coverage
        self.profile = profile

    def _retention(self) -> Retention:
        """The profile's retention default for abstractions (durable without one); the database enforces floors."""
        return "durable" if self.profile is None else self.profile.retention.defaults.get("abstraction", "durable")

    async def infer(self, call: Call) -> Receipt | Rejected:
        started_ns = monotonic_ns()
        user = call.ctx.principal
        key = _text(call.arguments.get("idempotency_key"), "idempotency_key", limit=256)
        if self.profile is not None and "abstraction" not in self.profile.kinds:
            raise EntryError("validation_error", "kind_not_enabled_by_profile")
        statement = _text(call.arguments.get("statement"), "statement", limit=_STATEMENT_LIMIT)
        try:
            require_allowed(
                statement,
                call.arguments.get("predicate"),
                call.arguments.get("method"),
                call.arguments.get("ledger"),
            )
        except ProtectedAttributeError:
            return Rejected("protected_attribute_refused")
        facet = relation = None
        if (raw := call.arguments.get("predicate")) is not None:
            try:
                if isinstance(raw, Mapping) and "context" in raw:
                    relation = RelationPredicate.model_validate(raw)
                    if statement != relation.statement:
                        raise EntryError("validation_error", "predicate_statement_mismatch")
                else:
                    facet = FacetPredicate.model_validate(raw)
                    if self.profile is not None and facet.facet not in self.profile.facets:
                        raise EntryError("validation_error", "facet_not_enabled_by_profile")
                    if statement != facet.statement:
                        raise EntryError("validation_error", "facet_statement_mismatch")
            except ValidationError:
                raise EntryError("validation_error", "predicate_not_supported") from None
        try:
            scope = parse_scope(call.arguments.get("scope")).text
        except ScopeError:
            raise EntryError("validation_error", "scope_invalid") from None
        if not scope.startswith(f"/u/{user}/"):
            raise EntryError("forbidden")  # defence in depth: `scope_writable` already decided this
        method, caller_ledger, sources = (
            _method(call.arguments.get("method")),
            _ledger(call.arguments.get("ledger")),
            _sources(call.arguments.get("sources")),
        )
        async with self.runtime.session(user) as connection:
            if call.ctx.expected_deletion_epoch is not None:
                await guard_verification_commit(
                    connection, user, call.ctx.expected_deletion_epoch, schema_name=self.runtime.schema_name
                )
            if facet is not None or relation is not None:
                # Serialize replay, evidence and dissent reads with competing typed writes and erasure.
                await connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext(%s))", (user,))
            if (found := await replayed(self.runtime, connection, user, "infer", key)) is not None:
                return await self._receipt(connection, user, found)

            async def finish(result: Receipt | Rejected) -> Receipt | Rejected:
                if facet is not None or relation is not None:
                    succeeded = isinstance(result, Receipt)
                    operation = "infer_facet" if facet else "infer_relation"
                    digest = sha256((operation + ":" + key).encode()).hexdigest()
                    profile_hash = (
                        sha256(self.profile.model_dump_json().encode()).hexdigest() if self.profile else "default"
                    )
                    await CostLedger(connection, schema_name=self.runtime.schema_name).record(
                        user,
                        CostEvent(
                            operation_id=digest,
                            idempotency_key=digest + (":success" if succeeded else ":failure"),
                            operation=operation,
                            provider="local",
                            model="deterministic",
                            profile=profile_hash,
                            configuration_id="facet_v1" if facet else "relation_v1",
                            input_tokens=0,
                            output_tokens=0,
                            embedding_tokens=0,
                            cost_usd=Decimal(0),
                            attempt=1,
                            outcome="success" if succeeded else "failure",
                            latency_ms=Decimal(monotonic_ns() - started_ns) / 1_000_000,
                            provenance_ref=result.id if isinstance(result, Receipt) else None,
                        ),
                    )
                return result

            if not await self._all_own(connection, user, sources, read_set=call.ctx.read_set):
                # a derivation is same-tenant (migration 4): a source readable through a grant cannot be derived from
                raise EntryError("forbidden")
            try:
                if facet is None and relation is None:
                    derived = await derive_ledger(
                        connection,
                        user,
                        sources,
                        statement=statement,
                        scope_path=scope,
                        read_set=call.ctx.read_set,
                        schema_name=self.runtime.schema_name,
                    )
                else:
                    if relation is not None:
                        derived = await derive_relation_ledger(
                            connection,
                            user,
                            sources,
                            predicate=relation,
                            scope_path=scope,
                            read_set=call.ctx.read_set,
                            schema_name=self.runtime.schema_name,
                        )
                    else:
                        assert facet is not None
                        derived = await derive_facet_ledger(
                            connection,
                            user,
                            sources,
                            predicate=facet,
                            scope_path=scope,
                            read_set=call.ctx.read_set,
                            schema_name=self.runtime.schema_name,
                        )
            except LedgerError as exc:
                failed_counts = caller_ledger if caller_ledger is not None else LedgerCounts(0, 0, 0)
                failed_candidate = SoundnessCandidate(
                    source_ids=sources,
                    method=method,
                    ledger=failed_counts,
                    refutation_attempts=0,
                    negative_control_clean=False,
                )
                failed_assessment = assess_soundness(
                    failed_candidate,
                    tau_confidence=self.tau_confidence,
                    tau_coverage=self.tau_coverage,
                    method_registered=lambda _ref: True,
                )
                await record_soundness_assessment(
                    connection,
                    user_id=user,
                    candidate=failed_candidate,
                    assessment=failed_assessment,
                    tau_confidence=self.tau_confidence,
                    tau_coverage=self.tau_coverage,
                    schema_name=self.runtime.schema_name,
                )
                return await finish(Rejected(exc.code))

            probes = await run_refutation_probes(
                connection,
                user,
                None,
                sources,
                scope_path=scope,
                read_set=call.ctx.read_set,
                schema_name=self.runtime.schema_name,
            )
            derived_counts = LedgerCounts(derived.support, derived.counter, derived.undetermined)
            candidate = SoundnessCandidate(
                source_ids=sources,
                method=method,
                ledger=derived_counts,
                refutation_attempts=probes.attempts,
                negative_control_clean=probes.negative_control_clean,
            )
            # The registry was consulted by the entry point (`registered_method`); a call that reaches here is
            # registered.
            assessment = assess_soundness(
                candidate,
                tau_confidence=self.tau_confidence,
                tau_coverage=self.tau_coverage,
                method_registered=lambda _ref: True,
            )
            await record_soundness_assessment(
                connection,
                user_id=user,
                candidate=candidate,
                assessment=assessment,
                tau_confidence=self.tau_confidence,
                tau_coverage=self.tau_coverage,
                schema_name=self.runtime.schema_name,
            )
            if caller_ledger is not None and (
                caller_ledger.support,
                caller_ledger.counter,
                caller_ledger.undetermined,
            ) != (derived.support, derived.counter, derived.undetermined):
                return await finish(Rejected("ledger_mismatch"))
            if not assessment.creation.allowed:
                return await finish(Rejected(assessment.creation.reasons[0]))
            # I16, the reader half of `dissent`: a constraint the user recorded is consulted before anything is
            # written, so the same element cannot be silently re-learned. Refused as a recorded `Rejected` rather than
            # an error, exactly like a soundness refusal: the call was well formed, the answer is "no".
            if await self._blocked(connection, user, scope, method, facet.key if facet else "statement"):
                return await finish(Rejected("negative_constraint_active"))
            version_id, recorded = new_id("v"), await now(connection)
            await commit_initial_version(
                connection,
                CandidateVersionInput(
                    version_id=version_id,
                    memory_key=new_id("ab"),
                    user_id=user,
                    scope_path=scope,
                    method_id=method.method_id,
                    subject_key="self",
                    predicate_key="statement",
                    semantic_slot=facet.key if facet else ("recurring_relation" if relation else None),
                    um_facet=facet.facet if facet else None,
                    single_valued=False,
                    content=statement,
                    valid_from=recorded,
                    valid_from_basis="inferred",
                    layer="persona",  # derives kind='abstraction', lifecycle='inferred' (migration 5)
                    confidence=None,  # the bound is the confidence of an inference, and it is not computed here
                    derivations=tuple(
                        DerivationInput(source_version_id=source, derivation_type="consolidation")
                        for source in sources
                    ),
                ),
                schema_name=self.runtime.schema_name,
            )
            closure = await compute_closure(connection, user, version_id, schema_name=self.runtime.schema_name)
            expires_at = None
            if facet is not None:
                days = HALF_LIFE_DAYS[facet.facet]
                if self.profile is not None:
                    days = self.profile.abstraction_expiry.days_by_facet.get(facet.facet, days)
                expires_at = expiry_instant(recorded, days)
            await self._fill_ledger(
                connection,
                user,
                version_id,
                derived_counts,
                refutation_attempts=probes.attempts,
                closed_over_hash=closure.digest,
                expires_at=expires_at,
                confidence=assessment.confidence_lower if facet else None,
                confidence_method_id=method.method_id if facet else None,
            )
            await self._promote_sources(connection, user, sources)
            await self._stamp(connection, call, version_id)
            await remember(self.runtime, connection, user, "infer", key, version_id)
            return await finish(await self._receipt(connection, user, version_id))

    async def _blocked(
        self, connection: AsyncConnection, user: str, scope: str, method: MethodRef, predicate_key: str
    ) -> bool:
        """Whether an un-lifted ``negative_constraint`` blocks this element (``I16``).

        Legacy untyped statements share the generic key. A typed facet keys the constraint
        by its canonical facet, slot and choice across versions of the same method family.
        """
        async with connection.cursor(row_factory=tuple_row) as cursor:
            await cursor.execute(
                sql.SQL(
                    "SELECT EXISTS (SELECT 1 FROM {c} AS c"
                    " JOIN {m} AS m ON m.id = %s AND m.name = c.method_family"
                    " WHERE c.user_id = %s AND c.scope_path = %s AND c.predicate_key = %s"
                    " AND c.lifted_at IS NULL)"
                ).format(c=self.runtime.table("negative_constraint"), m=self.runtime.table("method")),
                (method.method_id, user, scope, predicate_key),
            )
            row = await cursor.fetchone()
        return bool(row is not None and row[0])

    async def _promote_sources(self, connection: AsyncConnection, user: str, sources: Sequence[str]) -> None:
        """The promotion event of ``V2-D70``: durable knowledge must not rest on sources that expire.

        When the bound profile sets ``retention.promote_to_durable``, each ``session`` source of the new (durable)
        abstraction becomes ``durable`` in this transaction, and each promotion is recorded as a content-free
        ``retention_promoted`` audit event with a static reason (``V2-D10``: promotion carries a recorded reason).
        ``working`` sources keep their own purge semantics (``E-026``); nothing is ever demoted here.
        """
        if self.profile is None or not self.profile.retention.promote_to_durable:
            return
        async with connection.cursor(row_factory=tuple_row) as cursor:
            await cursor.execute(
                sql.SQL(
                    "UPDATE {t} SET retention = 'durable' WHERE id = ANY(%s) AND user_id = %s "
                    "AND retention = 'session' RETURNING id, kind"
                ).format(t=self.runtime.table("memory_version")),
                (list(sources), user),
            )
            promoted = await cursor.fetchall()
            for version_id, kind in promoted:
                await cursor.execute(
                    sql.SQL(
                        "INSERT INTO {a} (id, user_id, memory_ref, event_type, event_at, details) "
                        "VALUES (%s, %s, %s, 'retention_promoted', pg_catalog.transaction_timestamp(), %s)"
                    ).format(a=self.runtime.table("audit_event")),
                    (
                        f"audit-{uuid4().hex}",
                        user,
                        str(version_id),
                        Jsonb(content_free_details({"reason_code": "derived_into_durable", "kind": str(kind)})),
                    ),
                )

    async def _all_own(
        self,
        connection: AsyncConnection,
        user: str,
        sources: Sequence[str],
        *,
        read_set: object | None = None,
    ) -> bool:
        if not sources:
            return True
        from custom_memory_engine.scope.access import ReadSet, row_visible

        checked_read_set = read_set if isinstance(read_set, ReadSet) else None
        async with connection.cursor(row_factory=tuple_row) as cursor:
            await cursor.execute(
                sql.SQL("SELECT id, scope_path, visibility FROM {t} WHERE id = ANY(%s) AND user_id = %s").format(
                    t=self.runtime.table("memory_version")
                ),
                (list(sources), user),
            )
            visible_ids = {
                str(row[0])
                for row in await cursor.fetchall()
                if checked_read_set is None or row_visible(checked_read_set, row[1], row[2])
            }
        return len(visible_ids) == len(sources)

    async def _fill_ledger(
        self,
        connection: AsyncConnection,
        user: str,
        version_id: str,
        ledger: LedgerCounts,
        *,
        refutation_attempts: int,
        closed_over_hash: str,
        expires_at: datetime | None,
        confidence: float | None,
        confidence_method_id: str | None,
    ) -> None:
        """Replace the zero ledger the insert trigger created with the derived ledger and closure hash (``I15``)."""
        async with connection.cursor() as cursor:
            await cursor.execute(
                sql.SQL(
                    "UPDATE {t} SET support_count = %s, counter_count = %s, undetermined_count = %s, "
                    "opportunity_count = %s, refutation_attempts = %s, closed_over_hash = %s, "
                    "expires_at = %s, confidence = %s, confidence_method_id = %s "
                    "WHERE version_id = %s AND user_id = %s"
                ).format(t=self.runtime.table("abstraction_stats")),
                (
                    ledger.support,
                    ledger.counter,
                    ledger.undetermined,
                    ledger.opportunity,
                    refutation_attempts,
                    closed_over_hash,
                    expires_at,
                    confidence,
                    confidence_method_id,
                    version_id,
                    user,
                ),
            )
            if cursor.rowcount != 1:
                raise EntryError("validation_error", "ledger_not_recorded")

    async def _stamp(self, connection: AsyncConnection, call: Call, version_id: str) -> None:
        """Creator, tier (migration 12) and the profile's retention default, set once."""
        retention = self._retention()
        async with connection.cursor() as cursor:
            await cursor.execute(
                sql.SQL(
                    "UPDATE {t} SET created_by = %s, created_tier = %s WHERE id = %s AND user_id = %s "
                    "AND created_by IS NULL"
                ).format(t=self.runtime.table("memory_version")),
                (call.ctx.principal, call.ctx.tier, version_id, call.ctx.principal),
            )
            if retention != "durable":
                await cursor.execute(
                    sql.SQL("UPDATE {t} SET retention = %s WHERE id = %s AND user_id = %s").format(
                        t=self.runtime.table("memory_version")
                    ),
                    (retention, version_id, call.ctx.principal),
                )

    async def _receipt(self, connection: AsyncConnection, user: str, version_id: str) -> Receipt:
        """The answer is read back from what was recorded, exactly as a replay reads it."""
        async with connection.cursor(row_factory=tuple_row) as cursor:
            await cursor.execute(
                sql.SQL("SELECT lower(recorded_range) FROM {t} WHERE id = %s AND user_id = %s").format(
                    t=self.runtime.table("memory_version")
                ),
                (version_id, user),
            )
            row = await cursor.fetchone()
        recorded = row[0] if row is not None and row[0] is not None else await now(connection)
        return Receipt(version_id, "inferred", recorded)


def register_infer_handlers(
    engine: Engine,
    runtime: Runtime,
    *,
    tau_confidence: float = DEFAULT_TAU_CONFIDENCE,
    tau_coverage: float = DEFAULT_TAU_COVERAGE,
    profile: Profile | None = None,
) -> InferHandlers:
    """Wire ``infer`` onto ``engine``. The thresholds are required: ``V2-D30`` has not fixed their values."""
    handlers = InferHandlers(runtime, tau_confidence=tau_confidence, tau_coverage=tau_coverage, profile=profile)
    table: Mapping[str, Handler] = {"infer": handlers.infer}
    for name, handler in table.items():
        engine.register(name, handler)
    return handlers


__all__ = ["InferHandlers", "register_infer_handlers"]

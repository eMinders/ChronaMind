"""Handlers for grounded write operations: ``ingest_episode``, ``ingest_turn``, ``assert``, and ``ingest_artifact``.

* ``ingest_episode`` records an ``observed`` episode of a declared source (``turn``, ``external``, ``tool``, ``file``,
  or ``event``) under the requested scope path. No validation gate runs because an episode records an observation.
* ``ingest_turn`` persists a verbatim dialogue ``turn`` (``user`` or ``assistant``) under the caller's tenant scope,
  commits its ``observed`` episode backed by that turn row, and enqueues ``semantic_extraction`` when slow-lane
  extraction is enabled (``V2-D140``).
* ``assert`` / ``ingest_artifact`` send a claim or procedure through the validation gate
  (``engine.ingest.apply_candidate``) and return ``asserted``, ``contested``, or ``Rejected``; procedures may carry
  ``preconditions`` and ``steps``.

Under a bound profile, any source or evidence type not declared by the profile's extractors is refused.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Literal, cast

import structlog
from psycopg import AsyncConnection, sql
from psycopg.errors import ForeignKeyViolation, UniqueViolation
from psycopg.rows import tuple_row

from custom_memory_engine.api.entry import Call, Engine, EntryError, Handler
from custom_memory_engine.api.runtime import (
    Receipt,
    Rejected,
    Runtime,
    change_visibility,
    new_id,
    now,
    remember,
    replayed,
)
from custom_memory_engine.engine.gate import AssertionMode as AssertMode
from custom_memory_engine.engine.hybrid import RecallError, slot_for_dimension
from custom_memory_engine.engine.ingest import TurnInput, apply_candidate, attach_embedding, persist_turn
from custom_memory_engine.engine.procedure_shape import ProcedureShape, ProcedureShapeError, parse_shape, record_shape
from custom_memory_engine.engine.transactions import CandidateVersionInput, EvidenceInput, commit_initial_version
from custom_memory_engine.grounding.sources import canonical_hash
from custom_memory_engine.model.axes import FACETS, Kind, Retention
from custom_memory_engine.profile import Profile
from custom_memory_engine.queue.worker import enqueue
from custom_memory_engine.scope.paths import ScopeError, parse_scope
from custom_memory_engine.semantic.contracts import Embedder
from custom_memory_engine.semantic.slots import SlotError, normalize_slot
from custom_memory_engine.semantic.slow_lane import enqueue_slow_lane

logger = structlog.get_logger(__name__)

# tool/file/event/paper are declared non-turn source types; turn and external are general source types.
_SOURCE_TYPES = ("turn", "external", "tool", "file", "event", "paper")
# Kinds that the assert / ingest_artifact path accepts. Abstractions come from `infer`.
_ASSERTABLE_KINDS = frozenset({"claim", "procedure"})
#: The roles a non-`turn` source may declare (see :func:`_source`). Deliberately the same vocabulary as a turn's role:
#: one ladder, expressed either by a cited row or by the application's own record of who spoke.
_EVIDENCE_ROLES = frozenset({"user", "assistant", "system"})
#: Roles admitted on a ``turn`` row (`001_full_schema.sql`: `CHECK (role IN ('user', 'assistant'))`).
_TURN_ROLES = ("user", "assistant")
_CONTENT_LIMIT = 20_000
#: The closed structural vocabularies a claim may declare (``semantic.contracts``). Restated as tuples here so a bad
#: value is a static ``validation_error`` before any statement runs.
_ASSERTION_MODES = ("asserted", "hedged", "hypothetical", "planned", "quoted", "third_party", "joking")
_CARDINALITIES = ("single", "multi", "event")
#: Who may read an artifact beyond its owner (`I7`): set at insertion here, or later by `set_visibility`.
_VISIBILITIES = ("private", "project", "shared")


def _text(value: object, field: str, *, limit: int = 512) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise EntryError("validation_error", f"{field}_required")
    return value


def _when(value: object, field: str) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise EntryError("validation_error", f"{field}_invalid") from None
    else:
        raise EntryError("validation_error", f"{field}_invalid")
    if parsed.tzinfo is None:
        raise EntryError("validation_error", f"{field}_must_carry_a_timezone")
    return parsed.astimezone(UTC)


def _scope_path(raw: object, user: str) -> str | None:
    """The canonical text of the caller's explicit ``scope`` argument (full paths, never expanded).

    The path is used exactly as given: no profile ``scope_root`` is applied and nothing is constructed from it.
    Through :meth:`Engine.call` the argument is always present, because the entry point's ``scope_writable``
    condition refuses an omitted scope (``scope_required``) and one outside ``/u/<user>/`` (``forbidden``) before
    this runs; the namespace check here is defence in depth. ``None`` is reachable only by an in-process caller
    that bypasses the entry point.
    """
    if raw is None:
        return None
    try:
        path = parse_scope(raw)
    except ScopeError:
        raise EntryError("validation_error", "scope_invalid") from None
    if not path.text.startswith(f"/u/{user}/"):
        raise EntryError("forbidden")
    return path.text


def _choice(value: object, field: str, allowed: Sequence[str], default: str | None) -> str | None:
    """One value of a closed vocabulary, or the caller's default when absent. Anything else is a static refusal."""
    if value is None:
        return default
    if not isinstance(value, str) or value not in allowed:
        raise EntryError("validation_error", f"{field}_invalid")
    return value


def _source(raw: object) -> Mapping[str, object]:
    """Validate a ``SourceRef``.

    A non-``turn`` source may declare ``role``: ``user``, ``assistant`` or ``system``. It exists for the one case the
    engine cannot see by itself -- an application that keeps its own transcript and cites *that* as the evidence (the
    ChronaMind app's session log). Without it every such claim would be quarantined as third-party, which
    would make the engine unusable for the only deployment it has. A ``turn`` source may **not** declare a role: there
    the role is a column of the row being cited, and a caller-supplied copy of it would be a second source of truth.
    """
    if not isinstance(raw, Mapping):
        raise EntryError("validation_error", "source_invalid")
    if raw.get("type") not in _SOURCE_TYPES:
        raise EntryError("validation_error", "source_type_not_declared")
    _text(raw.get("ref"), "source_ref")
    digest = raw.get("content_hash")
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise EntryError("validation_error", "content_hash_invalid")
    role = raw.get("role")
    if role is not None:
        if raw.get("type") == "turn":
            raise EntryError("validation_error", "source_role_not_allowed_for_turn")
        if role not in _EVIDENCE_ROLES:
            raise EntryError("validation_error", "source_role_invalid")
    return raw


def _evidence_for_source(source: Mapping[str, object], span: str, *, turn_role: str | None = None) -> EvidenceInput:
    """Build an ``EvidenceInput`` from a validated source mapping.

    ``turn`` sources link to a turn row and carry the turn's role in ``evidence_role`` so ``authority_rank`` derives
    the speaker's authority (`USER`/`ASSISTANT`). Non-turn sources preserve any validated ``source.role`` in
    ``evidence_role`` (defaulting to ``'primary'`` when omitted), so authenticated ``external`` writes carrying
    ``role='user'`` retain ``USER`` authority (`V2-D140`, migration 39) while unattributed external and
    ``tool``/``file``/``event``/``paper`` sources remain ``THIRD_PARTY``.
    """
    ref = str(source["ref"])
    if source["type"] == "turn":
        # Caller pre-validated the hash matches the turn text before calling this helper.
        return EvidenceInput(turn_id=ref, evidence_span=span, evidence_role=turn_role or "primary")
    content_hash = str(source["content_hash"])
    # `_source` admitted only `_SOURCE_TYPES`, so a non-turn type is one of these five
    reference_type = cast(Literal["external", "tool", "file", "event", "paper"], source["type"])
    raw_role = source.get("role")
    evidence_role = str(raw_role) if isinstance(raw_role, str) else "primary"
    return EvidenceInput(
        source_type=reference_type,
        source_ref=ref,
        content_hash=content_hash,
        evidence_span=span,
        evidence_role=evidence_role,
    )


def _carries_authoritative_speaker(source: Mapping[str, object]) -> bool:
    """Whether ``source`` can ground an unquarantined assertion (``turn`` or authenticated ``external`` user/system).

    ``tool``, ``file``, ``event``, and ``paper`` sources are always third-party (``authority_rank = 3``, ``T-31``)
    even when a caller supplies a ``role``. ``external`` sources with ``role = 'assistant'`` are also quarantined
    rather than
    asserted as user facts.
    """
    return source["type"] == "turn" or (source["type"] == "external" and source.get("role") in ("user", "system"))


def _sequence_no(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 2_147_483_647:
        raise EntryError("validation_error", "sequence_no_invalid")
    return value


def _tenant_session_id(user: str, scope: str | None, session_ref: str) -> str:
    """Derive a tenant- and scope-isolated session id from ``(user, scope, session_ref)`` (T-27)."""
    resolved_scope = scope or f"/u/{user}/"
    return f"sess_{canonical_hash(f'{user}\x1f{resolved_scope}\x1f{session_ref}')[:32]}"


def _bounded_evidence_span(text: str, *, max_bytes: int = 256) -> str:
    """Return a non-blank verbatim prefix of ``text`` fitting within ``max_bytes`` UTF-8 bytes.

    ``memory_evidence.span`` is part of a B-tree primary key (2,704-byte PostgreSQL index tuple cap), so storing
    a 20,000-character message verbatim in ``evidence_span`` can fail with ``ProgramLimitExceeded`` even though
    ``turn.content`` and ``memory_version.content`` store the full text verbatim.
    """
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    prefix = encoded[:max_bytes].decode("utf-8", errors="ignore")
    if prefix.strip():
        return prefix
    # Rare fallback: leading whitespace exceeded max_bytes; slice from the first non-space character.
    stripped = text.lstrip()
    return stripped.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore") or stripped[0]


def _procedure_shape(kind: object, preconditions: object, steps: object) -> ProcedureShape | None:
    """The validated shape of a procedure write, or ``None`` when the caller gave neither field.

    Validated once, here, before any statement runs. A shape on any other kind is refused rather than dropped: a caller
    who sent preconditions believes they were stored. Both refusals are ``validation_error`` (``API_V2.md`` 4.3).
    """
    if preconditions is None and steps is None:
        return None
    if kind != "procedure":
        raise EntryError("validation_error", "procedure_shape_requires_a_procedure")
    try:
        return parse_shape(preconditions, steps)
    except ProcedureShapeError as error:
        raise EntryError("validation_error", error.code) from None


async def _stored(runtime: Runtime, connection: AsyncConnection, user: str, version_id: str) -> bool:
    """Whether the gate stored a row for ``version_id`` (it does not when it reinforces a duplicate)."""
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL("SELECT 1 FROM {t} WHERE id = %s AND user_id = %s").format(t=runtime.table("memory_version")),
            (version_id, user),
        )
        return await cursor.fetchone() is not None


async def _turns(
    runtime: Runtime, connection: AsyncConnection, user: str, ids: Sequence[str]
) -> dict[str, tuple[str, str]]:
    """The caller's own turns, as ``{id: (role, content)}``. A turn that is absent or not theirs is simply missing."""
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL("SELECT id, role, content FROM {t} WHERE id = ANY(%s) AND user_id = %s").format(
                t=runtime.table("turn")
            ),
            (list(ids), user),
        )
        return {str(r[0]): (str(r[1]), str(r[2])) for r in await cursor.fetchall()}


async def _stamp_creator(runtime: Runtime, connection: AsyncConnection, call: Call, version_id: str) -> None:
    """Record who created the artifact and as which tier (migration 12); set once."""
    async with connection.cursor() as cursor:
        await cursor.execute(
            sql.SQL(
                "UPDATE {t} SET created_by = %s, created_tier = %s "
                "WHERE id = %s AND user_id = %s AND created_by IS NULL"
            ).format(t=runtime.table("memory_version")),
            (call.ctx.principal, call.ctx.tier, version_id, call.ctx.principal),
        )


async def _original_answer(
    runtime: Runtime, connection: AsyncConnection, user: str, version_id: str, effect: str
) -> Receipt | Rejected:
    """Rebuild the answer a replayed key first got: the gate's first recorded decision and the original belief time.

    A later adjudication of a held candidate does not change what the original call answered. An episode has no
    decision and answers ``effect``.
    """
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL(
                "SELECT c.decision, c.reason_code, CASE WHEN c.decision = 'hold' THEN c.decided_at "
                "ELSE lower(v.recorded_range) END FROM {v} AS v LEFT JOIN LATERAL ("
                "SELECT decision, reason_code, decided_at FROM {c} WHERE candidate_version_id = v.id "
                "AND user_id = v.user_id ORDER BY decided_at, id LIMIT 1) AS c ON true "
                "WHERE v.id = %s AND v.user_id = %s"
            ).format(v=runtime.table("memory_version"), c=runtime.table("memory_conflict")),
            (version_id, user),
        )
        row = await cursor.fetchone()
    if row is None:  # the artifact was deleted since: its id is still the answer, its state is gone
        return Receipt(version_id, effect, await now(connection))
    decision, reason_code, recorded = row
    if decision == "reject":
        return Rejected(str(reason_code))
    if decision == "hold":
        effect = "contested"
    return Receipt(version_id, effect, recorded if isinstance(recorded, datetime) else await now(connection))


class IngestHandlers:
    """Write handlers bound to one :class:`Runtime`."""

    def __init__(
        self,
        runtime: Runtime,
        profile: Profile | None = None,
        embedder: Embedder | None = None,
        *,
        enqueue_extraction: bool = False,
    ) -> None:
        self.runtime = runtime
        self.profile = profile
        self.embedder: Embedder | None = embedder
        self.enqueue_extraction = enqueue_extraction

    async def _document_vector(self, content: str) -> tuple[tuple[float, ...], str] | None:
        """The row's vector and model id, or ``None`` when the deployment embeds nothing.

        Called **before** the write transaction opens: encoding is CPU-bound and takes tens of milliseconds, and a
        transaction held open across it holds a pooled connection for the duration. A model failure does not fail the
        write -- the user's message is durable whether or not the model is up, and losing it to a model hiccup would be
        a far worse outcome than a row the lexical arms must find -- but it is logged with a static code so the gap is
        visible, and the row stays findable by the two language-agnostic arms.
        """
        if self.embedder is None:
            return None
        try:
            vectors = await self.embedder.embed([content])
        except Exception as error:  # noqa: BLE001 - the write must not depend on the model being up
            logger.warning(
                "ingest_embedding_unavailable",
                code=getattr(error, "code", "embedding_failed"),
                error_type=type(error).__name__,
            )
            return None
        vector = tuple(float(value) for value in vectors[0]) if vectors else ()
        try:
            slot_for_dimension(len(vector))
        except RecallError as error:
            logger.warning("ingest_embedding_unavailable", code=error.code, error_type="RecallError")
            return None
        return vector, self.embedder.model

    # -- profile configuration: data, never a branch on the profile's name ------------------------------

    def _require_kind(self, kind: Kind) -> None:
        if self.profile is not None and kind not in self.profile.kinds:
            raise EntryError("validation_error", "kind_not_enabled_by_profile")

    def _require_source_type(self, source_type: object) -> None:
        """A bound profile admits only the source types its extractors declare.

        Without a profile nothing is narrowed: the declared ``SourceRef`` types of ``_SOURCE_TYPES`` apply, as before.
        """
        if self.profile is None:
            return
        if not any(source_type in extractor.source_types for extractor in self.profile.extractors):
            raise EntryError("validation_error", "source_type_not_enabled_by_profile")

    def _retention(self, kind: Kind) -> Retention:
        """The profile's retention default for ``kind`` (durable without one); the database enforces the floors."""
        return "durable" if self.profile is None else self.profile.retention.defaults.get(kind, "durable")

    async def _apply_retention(self, connection: AsyncConnection, user: str, version_id: str, kind: Kind) -> None:
        retention = self._retention(kind)
        if retention != "durable":
            async with connection.cursor() as cursor:
                await cursor.execute(
                    sql.SQL("UPDATE {t} SET retention = %s WHERE id = %s AND user_id = %s").format(
                        t=self.runtime.table("memory_version")
                    ),
                    (retention, version_id, user),
                )

    async def ingest_episode(self, call: Call) -> Receipt:
        user, key = call.ctx.principal, _text(call.arguments.get("idempotency_key"), "idempotency_key", limit=256)
        content = _text(call.arguments.get("content"), "content", limit=_CONTENT_LIMIT)
        source = _source(call.arguments.get("source"))
        self._require_source_type(source["type"])
        event_time = _when(call.arguments.get("event_time"), "event_time")
        scope = _scope_path(call.arguments.get("scope"), user)
        visibility = _choice(call.arguments.get("visibility"), "visibility", _VISIBILITIES, "private")
        self._require_kind("episode")
        span = _text(source.get("span") or source["ref"], "source_span")
        document = await self._document_vector(content)
        try:
            async with self.runtime.session(user) as connection:
                if (found := await replayed(self.runtime, connection, user, "ingest_episode", key)) is not None:
                    answer = await _original_answer(self.runtime, connection, user, found, "observed")
                    assert isinstance(answer, Receipt)  # an episode is never gated, so never rejected
                    return answer
                turn_role: str | None = None
                if source["type"] == "turn":
                    turn_id = str(source["ref"])
                    turns = await _turns(self.runtime, connection, user, [turn_id])
                    if turn_id not in turns:
                        raise EntryError("forbidden")  # absent and another user's are the same answer
                    if source["content_hash"] != canonical_hash(turns[turn_id][1]):
                        raise EntryError("validation_error", "content_hash_mismatch")
                    turn_role = turns[turn_id][0]
                evidence = _evidence_for_source(source, span, turn_role=turn_role)
                version_id = new_id("v")
                recorded = await now(connection)
                candidate = CandidateVersionInput(
                    version_id=version_id,
                    memory_key=new_id("ep"),
                    user_id=user,
                    scope_path=scope,
                    subject_key="self",
                    predicate_key="episode",
                    single_valued=False,
                    content=content,
                    valid_from=event_time or recorded,
                    valid_from_basis="explicit" if event_time else "inferred",
                    layer="episodic",
                    evidence=(evidence,),
                )
                await commit_initial_version(connection, candidate, schema_name=self.runtime.schema_name)
                if document is not None:
                    await attach_embedding(
                        connection,
                        version_id=version_id,
                        user_id=user,
                        embedding=document[0],
                        embedding_model=document[1],
                        schema_name=self.runtime.schema_name,
                    )
                await _stamp_creator(self.runtime, connection, call, version_id)
                await self._apply_retention(connection, user, version_id, "episode")
                if visibility is not None and visibility != "private":
                    await change_visibility(connection, version_id, visibility, schema_name=self.runtime.schema_name)
                await remember(self.runtime, connection, user, "ingest_episode", key, version_id)
                if self.enqueue_extraction and source["type"] == "turn" and turn_role == "user":
                    job = enqueue_slow_lane(
                        job_id=new_id("job"),
                        user_id=user,
                        turn_id=str(source["ref"]),
                        extractor_version="default",
                        candidate_fingerprint=canonical_hash(content),
                    )
                    await enqueue(connection, job, schema_name=self.runtime.schema_name)
                answer = await _original_answer(self.runtime, connection, user, version_id, "observed")
                assert isinstance(answer, Receipt)
                return answer
        except ForeignKeyViolation:
            raise EntryError("forbidden") from None

    async def ingest_turn(self, call: Call) -> Receipt:
        """Persist a verbatim chat turn and its ``observed`` episode under RLS, enqueueing slow-lane extraction."""
        user = call.ctx.principal
        key = _text(call.arguments.get("idempotency_key"), "idempotency_key", limit=256)
        session_ref = _text(call.arguments.get("session_ref"), "session_ref", limit=256)
        sequence_no = _sequence_no(call.arguments.get("sequence_no"))
        role = _choice(call.arguments.get("role"), "role", _TURN_ROLES, None)
        if role is None:
            raise EntryError("validation_error", "role_invalid")
        content = _text(call.arguments.get("content"), "content", limit=_CONTENT_LIMIT)
        event_time = _when(call.arguments.get("event_time"), "event_time")
        scope = _scope_path(call.arguments.get("scope"), user)
        visibility = _choice(call.arguments.get("visibility"), "visibility", _VISIBILITIES, "private")
        raw_legacy = call.arguments.get("legacy_episode_key")
        legacy_episode_key = None if raw_legacy is None else _text(raw_legacy, "legacy_episode_key", limit=256)
        self._require_kind("episode")
        self._require_source_type("turn")
        document = await self._document_vector(content)
        session_id = _tenant_session_id(user, scope, session_ref)
        try:
            async with self.runtime.session(user) as connection:
                if (found := await replayed(self.runtime, connection, user, "ingest_turn", key)) is not None:
                    answer = await _original_answer(self.runtime, connection, user, found, "observed")
                    assert isinstance(answer, Receipt)
                    return answer
                # Bridge pre-V2-D140 `ingest_episode` (`episode:<key>`) receipts and durable erasure markers so
                # upgrading whole-history resends never duplicate live legacy episodes or resurrect erased chats.
                if (
                    legacy_episode_key is not None
                    and (
                        legacy := await replayed(self.runtime, connection, user, "ingest_episode", legacy_episode_key)
                    )
                    is not None
                ):
                    answer = await _original_answer(self.runtime, connection, user, legacy, "observed")
                    assert isinstance(answer, Receipt)
                    return answer
                recorded = await now(connection)
                occurred_at = event_time or recorded
                turn_id = new_id("turn")
                await persist_turn(
                    connection,
                    TurnInput(
                        turn_id=turn_id,
                        user_id=user,
                        session_id=session_id,
                        sequence_no=sequence_no,
                        role=cast(Literal["user", "assistant"], role),
                        content=content,
                        occurred_at=occurred_at,
                    ),
                    schema_name=self.runtime.schema_name,
                )
                evidence = EvidenceInput(
                    turn_id=turn_id,
                    evidence_span=_bounded_evidence_span(content),
                    evidence_role=role,
                )
                version_id = new_id("v")
                candidate = CandidateVersionInput(
                    version_id=version_id,
                    memory_key=new_id("ep"),
                    user_id=user,
                    scope_path=scope,
                    subject_key="self",
                    predicate_key="episode",
                    single_valued=False,
                    content=content,
                    valid_from=occurred_at,
                    valid_from_basis="explicit" if event_time else "inferred",
                    layer="episodic",
                    evidence=(evidence,),
                )
                await commit_initial_version(connection, candidate, schema_name=self.runtime.schema_name)
                if document is not None:
                    await attach_embedding(
                        connection,
                        version_id=version_id,
                        user_id=user,
                        embedding=document[0],
                        embedding_model=document[1],
                        schema_name=self.runtime.schema_name,
                    )
                await _stamp_creator(self.runtime, connection, call, version_id)
                await self._apply_retention(connection, user, version_id, "episode")
                if visibility is not None and visibility != "private":
                    await change_visibility(connection, version_id, visibility, schema_name=self.runtime.schema_name)
                await remember(self.runtime, connection, user, "ingest_turn", key, version_id)
                if self.enqueue_extraction and role == "user":
                    job = enqueue_slow_lane(
                        job_id=new_id("job"),
                        user_id=user,
                        turn_id=turn_id,
                        extractor_version="default",
                        candidate_fingerprint=canonical_hash(content),
                    )
                    await enqueue(connection, job, schema_name=self.runtime.schema_name)
                answer = await _original_answer(self.runtime, connection, user, version_id, "observed")
                assert isinstance(answer, Receipt)
                return answer
        except UniqueViolation:
            raise EntryError("validation_error", "turn_sequence_conflict") from None
        except ForeignKeyViolation:
            raise EntryError("forbidden") from None

    async def _assert(
        self,
        call: Call,
        content: str,
        evidence: object,
        event_range: object,
        entity_id: object = None,
        shape_fields: tuple[object, object] = (None, None),
        *,
        semantic_options: Mapping[str, object] | None = None,
    ) -> Receipt | Rejected:
        user, key = call.ctx.principal, _text(call.arguments.get("idempotency_key"), "idempotency_key", limit=256)
        options = semantic_options or {}
        assertion_mode = _choice(options.get("assertion_mode"), "assertion_mode", _ASSERTION_MODES, "asserted")
        cardinality = _choice(options.get("cardinality"), "cardinality", _CARDINALITIES, "multi")
        um_facet = _choice(options.get("um_facet"), "um_facet", FACETS, None)
        visibility = _choice(options.get("visibility"), "visibility", _VISIBILITIES, "private")
        try:
            semantic_slot = normalize_slot(options.get("semantic_slot"))
        except SlotError as error:
            raise EntryError("validation_error", error.code) from None
        # `subject_entity`: the entity this claim is about. Optional: absent keeps the v1 shape
        # (`subject_key='self'`), and `targets_readable` has already proved the entity is in the caller's read set.
        if entity_id is not None and (not isinstance(entity_id, str) or not entity_id.strip()):
            raise EntryError("validation_error", "entity_id_invalid")
        subject_key = "self"
        subject_entity_id: str | None = None
        if isinstance(entity_id, str):
            # The claim must live in the entity's own scope: naming an entity of another scope would attach this
            # scope's claim to it. Refused like an unknown entity, so the answer reveals nothing about either scope.
            target = call.targets.get(entity_id)
            if target is None or target.scope_path != _scope_path(call.arguments.get("scope"), user):
                raise EntryError("forbidden")
            subject_key = entity_id
            # the typed link (migration 19): `subject_key` carries the id for supersession, `subject_entity_id`
            # carries it for the foreign key that proves it exists in this scope
            subject_entity_id = entity_id
        kind = call.arguments.get("kind")
        if kind not in _ASSERTABLE_KINDS:
            raise EntryError(
                "validation_error", "kind_not_supported"
            )  # abstractions come from `infer`; episodes are never asserted
        self._require_kind(kind)  # type: ignore[arg-type]
        shape = _procedure_shape(kind, *shape_fields)
        if not isinstance(evidence, Sequence) or isinstance(evidence, str | bytes) or not evidence:
            raise EntryError("validation_error", "evidence_required")
        sources = [_source(item) for item in evidence]
        for source in sources:
            self._require_source_type(source["type"])
        spans = [_text(source.get("span"), "source_span") for source in sources]
        # Third-party evidence is accepted and structurally quarantined (T-31). A claim resting only on sources the
        # engine did not hear from the user (or an authenticated `external` user/system transcript) cannot be asserted
        # as fact — the caller's mode is overridden so `tool`/`file`/`event`/`paper` (even with a declared `role`) and
        # `external` assistant statements cannot bypass quarantine.
        if all(not _carries_authoritative_speaker(source) for source in sources):
            assertion_mode = "third_party"
        scope = _scope_path(call.arguments.get("scope"), user)
        start, end = (None, None)
        if event_range is not None:
            if not isinstance(event_range, Sequence) or isinstance(event_range, str | bytes) or len(event_range) != 2:
                raise EntryError("validation_error", "event_range_invalid")
            start, end = _when(event_range[0], "event_range"), _when(event_range[1], "event_range")
        document = await self._document_vector(content)
        async with self.runtime.session(user) as connection:
            if (found := await replayed(self.runtime, connection, user, "assert", key)) is not None:
                return await _original_answer(self.runtime, connection, user, found, "asserted")
            turn_ids = [str(source["ref"]) for source in sources if source["type"] == "turn"]
            turns = await _turns(self.runtime, connection, user, turn_ids) if turn_ids else {}
            if any(turn_id not in turns for turn_id in turn_ids):
                raise EntryError("forbidden")  # a missing turn and another user's turn are the same answer
            for source in sources:
                if source["type"] == "turn" and source["content_hash"] != canonical_hash(turns[str(source["ref"])][1]):
                    raise EntryError("validation_error", "content_hash_mismatch")
            version_id, recorded = new_id("v"), await now(connection)
            # layer: procedures and claims both use the semantic layer (the axes trigger allows 'procedure' as an
            # override kind when the layer is semantic; see schema/005_axes.sql)
            candidate = CandidateVersionInput(
                version_id=version_id,
                memory_key=new_id("st"),
                user_id=user,
                scope_path=scope,
                kind=str(kind) if kind == "procedure" else None,  # only supply when the trigger cannot infer it
                subject_key=subject_key,
                subject_entity_id=subject_entity_id,
                predicate_key="statement",
                semantic_slot=semantic_slot,
                cardinality_hint=cardinality,
                um_facet=um_facet,
                # `single_valued` is what switches the conflict pipeline on: only a single-valued claim can supersede
                # another, and only it is exclusive within its slot. `multi` remains non-exclusive.
                single_valued=cardinality == "single",
                content=content,
                valid_from=start or recorded,
                valid_until=end,
                valid_from_basis="explicit" if start else "inferred",
                assertion_mode=cast(AssertMode, assertion_mode),
                layer="semantic",
                evidence=tuple(
                    _evidence_for_source(
                        source,
                        span,
                        turn_role=turns[str(source["ref"])][0] if source["type"] == "turn" else None,
                    )
                    for source, span in zip(sources, spans, strict=True)
                ),
            )
            await apply_candidate(
                connection,
                candidate,
                # every turn cited, as `(role, content)`: the gate's span check needs the text of each
                evidence_turns=[turns[turn_id] for turn_id in dict.fromkeys(turn_ids)],
                schema_name=self.runtime.schema_name,
                embedding=None if document is None else document[0],
                embedding_model=None if document is None else document[1],
            )
            if shape is not None and await _stored(self.runtime, connection, user, version_id):
                # the procedure's preconditions and steps, in the same transaction as the procedure itself. The
                # gate may store no row for this candidate (it reinforces an identical existing version instead);
                # then there is no procedure to attach a shape to, and the existing version keeps its own.
                await record_shape(
                    connection, user_id=user, version_id=version_id, shape=shape, schema_name=self.runtime.schema_name
                )
            await _stamp_creator(self.runtime, connection, call, version_id)
            await self._apply_retention(connection, user, version_id, kind)  # type: ignore[arg-type]
            stored = await _stored(self.runtime, connection, user, version_id)
            if visibility is not None and visibility != "private" and stored:
                await change_visibility(connection, version_id, visibility, schema_name=self.runtime.schema_name)
            await remember(self.runtime, connection, user, "assert", key, version_id)
            # the answer is read back from what was recorded, exactly as a replay reads it
            return await _original_answer(self.runtime, connection, user, version_id, "asserted")

    async def assert_(self, call: Call) -> Receipt | Rejected:
        return await self._assert(
            call,
            _text(call.arguments.get("content"), "content", limit=_CONTENT_LIMIT),
            call.arguments.get("evidence"),
            call.arguments.get("event_range"),
            call.arguments.get("subject_entity"),
            (call.arguments.get("preconditions"), call.arguments.get("steps")),
            semantic_options=call.arguments,
        )

    async def ingest_artifact(self, call: Call) -> Receipt | Rejected:
        candidate = call.arguments.get("candidate")
        if not isinstance(candidate, Mapping):
            raise EntryError("validation_error", "candidate_invalid")
        return await self._assert(
            call,
            _text(candidate.get("content"), "content", limit=_CONTENT_LIMIT),
            call.arguments.get("evidence"),
            candidate.get("event_range"),
            shape_fields=(candidate.get("preconditions"), candidate.get("steps")),
            semantic_options={**call.arguments, **candidate},
        )


def register_ingest_handlers(
    engine: Engine,
    runtime: Runtime,
    profile: Profile | None = None,
    *,
    embedder: Embedder | None = None,
    enqueue_extraction: bool = False,
) -> IngestHandlers:
    """Wire ``ingest_episode``, ``ingest_turn``, ``assert`` and ``ingest_artifact`` onto ``engine``."""
    handlers = IngestHandlers(runtime, profile, embedder, enqueue_extraction=enqueue_extraction)
    table: Mapping[str, Handler] = {
        "ingest_episode": handlers.ingest_episode,
        "ingest_turn": handlers.ingest_turn,
        "assert": handlers.assert_,
        "ingest_artifact": handlers.ingest_artifact,
    }
    for name, handler in table.items():
        engine.register(name, handler)
    return handlers


__all__ = ["IngestHandlers", "register_ingest_handlers"]

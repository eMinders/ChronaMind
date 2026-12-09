"""``SemanticIngestor``: the fast/slow lane that turns a turn into governed claims.

The engine already had the hard half -- provenance, bi-temporal supersession, RLS, channel separation, deletion
closure -- and no way in for un-structured text: ``api.ingest_handlers`` accepts pre-extracted claims plus a verbatim
span, and every consumer that wanted to feed it raw conversation had to reinvent the extraction, the grounding and the
conflict classification itself. In practice that means each consumer either reimplements governance badly or bypasses
it.

This module is the missing front door, and it is built as the **two lanes** MemOS and Honcho converge on, because the
latency budget and the correctness budget are not the same budget:

**Fast lane** (synchronous, milliseconds, no model). The turn is persisted and its episode is committed immediately
through the same write path every other artifact uses. From that instant the turn is durable, searchable by the
language-agnostic lexical arms, and inside the deletion boundary -- so a user who says something and immediately asks
about it is answered, and a user who deletes it has it actually deleted.

**Slow lane** (synchronous in this method, asynchronous in a deployment). One structured extraction per unit of text,
then per claim: deterministic grounding, the authority ladder, the three-stage conflict resolution, and only then the
governed write. Every failure mode is a *typed refusal with a reason recorded*, never a silent drop:
``grounding_failed``, ``authority_quarantine``, ``adjudicated_contradiction``. A claim that is refused leaves a row in
``memory_conflict`` (or a `conflict` association), which is what makes a model's mistake visible instead of invisible.

**Why the lanes are one method with a policy, not two code paths.** A deployment chooses how much of the slow lane runs
per call (``extract=False`` for a pure fast write, ``adjudicate=False`` for grounding without a second model) and every
combination is a *supported* configuration, so an ablation measures the same code the product runs. Two
code paths would let the measured system diverge from the shipped one, which is the defect the whole phase exists to
remove.

**What is never done here.** No embeddings are computed, no model is called, and no table is written directly: the
caller injects an :class:`~custom_memory_engine.semantic.contracts.Embedder`, a
:class:`~custom_memory_engine.semantic.contracts.StructuredExtractor` and a
:class:`~custom_memory_engine.semantic.contracts.RelationAdjudicator`, and every row goes through
``engine.ingest``/``engine.transactions`` exactly as ``assert`` does. That is what keeps RLS, the GiST exclusion and
the provenance trigger in charge.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, Protocol, runtime_checkable

import structlog
from psycopg import AsyncConnection, sql
from psycopg.rows import tuple_row

from custom_memory_engine.clock import ClockTick, allocate_clock
from custom_memory_engine.engine.artifact_provenance import (
    ResolutionStage,
    record_artifact_provenance,
    record_entity_mention,
    record_entity_provenance,
)
from custom_memory_engine.engine.gate import GateDecision, record_decision
from custom_memory_engine.engine.ingest import (
    DEFAULT_EMBEDDING_MODEL,
    TurnInput,
    apply_candidate,
    persist_turn,
)
from custom_memory_engine.engine.transactions import CandidateVersionInput, EvidenceInput, stage_candidate
from custom_memory_engine.semantic import authority, conflict, contextual, entities, grounding, slots, temporal
from custom_memory_engine.semantic.contracts import (
    AdjudicatedRelation,
    Embedder,
    ExtractedClaim,
    ExtractionRequest,
    ExtractionResult,
    PreferenceOffer,
    RelationAdjudicator,
    StructuredExtractor,
)

logger = structlog.get_logger(__name__)

#: How a claim fared. ``observed`` means the fast lane stored the turn; the rest describe the slow lane's verdict.
type Outcome = Literal["observed", "written", "reinforced", "superseded", "conflict", "quarantined", "rejected"]


@dataclass(frozen=True, slots=True)
class ClaimOutcome:
    """One claim's fate, with the static reason a caller can act on and an operator can audit."""

    outcome: Outcome
    reason_code: str
    version_id: str | None = None
    existing_version_id: str | None = None


@dataclass(frozen=True, slots=True)
class IngestionReport:
    """Everything one ingestion did, in order: the fast lane's receipt plus one outcome per claim."""

    turn_id: str
    episode_id: str | None
    claims: tuple[ClaimOutcome, ...] = ()
    extractor_version: str = ""
    #: Content-free diagnostics, safe to log: counts, token totals, the model's identity. Never a value from the text.
    diagnostics: dict[str, int | str] = field(default_factory=dict)

    @property
    def written(self) -> tuple[ClaimOutcome, ...]:
        return tuple(item for item in self.claims if item.outcome in ("written", "superseded", "reinforced"))


@runtime_checkable
class EpisodeWriter(Protocol):
    """The fast lane's write, injected so this module owns no SQL and no transaction of its own.

    A deployment passes the engine's own ``ingest_episode`` behaviour; a test passes a recorder. The signature is the
    turn plus its scope, and the answer is the persisted episode's id (``None`` when the profile forbids episodes).
    """

    async def __call__(
        self, connection: AsyncConnection, *, user_id: str, scope_path: str, turn: TurnInput, span: str
    ) -> str | None: ...


class IngestionError(ValueError):
    """A static code; never carries the turn's text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def ingest_turn(
    connection: AsyncConnection,
    *,
    user_id: str,
    scope_path: str,
    turn: TurnInput,
    write_episode: EpisodeWriter,
    extractor: StructuredExtractor | None = None,
    embedder: Embedder | None = None,
    adjudicator: RelationAdjudicator | None = None,
    entity_adjudicator: entities.EntityAdjudicator | None = None,
    schema_name: str = "cme_engine",
    context: Sequence[str] = (),
    language: str | None = None,
    similarity_floor: float | None = None,
    include_current_self_preferences: bool = False,
    preference_offers: Sequence[PreferenceOffer] = (),
    contextual_preference_extraction: bool = False,
) -> IngestionReport:
    """Persist ``turn`` immediately, then understand it. The caller owns the transaction and ``app.user_id``.

    ``extractor=None`` is the pure fast lane: the turn is recorded and nothing else happens. That is the configuration
    a latency-critical deployment runs on the request path, enqueueing the slow lane separately with this same function
    called again on a background worker (the turn insert is idempotent, so a retry is safe).
    """
    if not isinstance(user_id, str) or not user_id.strip():
        raise IngestionError("user_id_required")
    if not isinstance(scope_path, str) or not scope_path.startswith(f"/u/{user_id}/"):
        # The same rule the write path enforces, checked before any statement so the failure is a typed code.
        raise IngestionError("scope_outside_the_callers_namespace")

    # --- fast lane: the verbatim turn is durable before anything is understood ----------------------------------
    await persist_turn(connection, turn, schema_name=schema_name)
    episode_id = await write_episode(connection, user_id=user_id, scope_path=scope_path, turn=turn, span=turn.content)
    report = IngestionReport(turn_id=turn.turn_id, episode_id=episode_id)
    if extractor is None:
        return report

    # --- slow lane: understand, validate, resolve, write ----------------------------------------------------
    request = ExtractionRequest(
        text=turn.content,
        occurred_at=turn.occurred_at.astimezone(UTC).isoformat(),
        language=language,
        scope_path=scope_path,
        context=tuple(context),
        preference_offers=tuple(preference_offers),
    )
    result: ExtractionResult = await extractor.extract(request)
    return await apply_extraction(
        connection,
        user_id=user_id,
        scope_path=scope_path,
        turn=turn,
        episode_id=episode_id,
        extraction=result,
        embedder=embedder,
        adjudicator=adjudicator,
        entity_adjudicator=entity_adjudicator,
        schema_name=schema_name,
        language=language,
        similarity_floor=similarity_floor,
        include_current_self_preferences=include_current_self_preferences,
        preference_offers=preference_offers,
        contextual_preference_extraction=contextual_preference_extraction,
    )


async def apply_extraction(
    connection: AsyncConnection,
    *,
    user_id: str,
    scope_path: str,
    turn: TurnInput,
    episode_id: str | None,
    extraction: ExtractionResult,
    embedder: Embedder | None = None,
    adjudicator: RelationAdjudicator | None = None,
    entity_adjudicator: entities.EntityAdjudicator | None = None,
    schema_name: str = "cme_engine",
    language: str | None = None,
    similarity_floor: float | None = None,
    clock_tick: ClockTick | None = None,
    include_current_self_preferences: bool = False,
    preference_offers: Sequence[PreferenceOffer] = (),
    contextual_preference_extraction: bool = False,
) -> IngestionReport:
    """Write one already-computed extraction.

    This is the seam the asynchronous lane needs. A worker must not hold a database transaction open
    across a network call to a model: the row locks, the clock watermark and the pooled connection would all be
    held for seconds, and a serialization retry would re-bill the model. So extraction happens outside the
    transaction, and so do the *judgements*: the worker passes the replay adapters of a
    :class:`~custom_memory_engine.semantic.judgements.AnswerSheet` prepared before the transaction opened
    , which answer from memory and never call a model. Passing live model adapters here is still
    possible — ``ingest_turn`` does, for in-process callers that own their latency — but it holds the tenant's clock
    for every call they make.
    """
    result = extraction
    # One belief instant for the whole transaction. `allocate_clock` allocates **once** per tenant transaction (the
    # watermark is transaction-local), so every claim this turn produces must share the tick it returns; allocating per
    # claim would raise `clock_already_allocated_in_transaction` on the second one. This is also the behaviour a turn
    # should have: several facts from one utterance are believed at one instant.
    # One tick per transaction: a caller that already allocated one (the async lane's `complete_one`, which allocates
    # before it invokes the writer) passes it in, because `allocate_clock` raises on a second allocation.
    tick = clock_tick if clock_tick is not None else await allocate_clock(connection, user_id, schema_name=schema_name)
    # Pre-batch embeddings once across all claims and distinct mention labels in this turn so multi-claim turns
    # pay one embedder round-trip instead of one per claim. Only embed claims that pass local grounding/slot checks.
    precomputed_vectors: dict[str, tuple[float, ...]] = {}
    if embedder is not None and len(result.claims) > 1:
        texts_to_embed: list[str] = []
        for claim in result.claims:
            if not grounding.ground_text(
                claim.content,
                claim.verbatim_quote,
                ((turn.content, turn.role),),
                declared_specifics=claim.specifics,
            ).grounded:
                continue
            try:
                temporal.resolve_claim_bounds(
                    claim.temporal, occurred_at=turn.occurred_at, assertion_mode=claim.assertion_mode
                )
                slots.normalize_slot(claim.semantic_slot)
            except (temporal.TemporalError, slots.SlotError):
                continue
            texts_to_embed.append(claim.content)
            texts_to_embed.extend(mention.label for mention in claim.entities)
        unique_texts = list(dict.fromkeys(texts_to_embed))
        if unique_texts:
            vectors = await embedder.embed(unique_texts)
            precomputed_vectors = {text: tuple(vector) for text, vector in zip(unique_texts, vectors, strict=True)}
    outcomes: list[ClaimOutcome] = []
    entity_counts: dict[str, int] = {}
    for claim in result.claims:
        outcome, claim_entities = await _ingest_claim(
            connection,
            user_id=user_id,
            scope_path=scope_path,
            turn=turn,
            claim=claim,
            extractor_version=result.extractor_version,
            embedder=embedder,
            adjudicator=adjudicator,
            entity_adjudicator=entity_adjudicator,
            clock_tick=tick,
            schema_name=schema_name,
            language=result.language or language,
            similarity_floor=similarity_floor,
            include_current_self_preferences=include_current_self_preferences,
            preference_offers=preference_offers,
            contextual_preference_extraction=contextual_preference_extraction,
            claim_index=len(outcomes),
            precomputed_vectors=precomputed_vectors,
        )
        outcomes.append(outcome)
        for stage, count in claim_entities.items():
            entity_counts[stage] = entity_counts.get(stage, 0) + count
    logger.info(
        "semantic_ingestion_completed",
        user_id=user_id,
        claims_extracted=len(result.claims),
        claims_written=sum(1 for item in outcomes if item.outcome == "written"),
        claims_refused=sum(1 for item in outcomes if item.outcome in ("rejected", "quarantined")),
    )
    return IngestionReport(
        turn_id=turn.turn_id,
        episode_id=episode_id,
        claims=tuple(outcomes),
        extractor_version=result.extractor_version,
        # The model's own diagnostics plus the entity-resolution counts: integers keyed by stage, so an operator sees
        # whether mentions are being created rather than matched, or ties keep appearing, without reading any text.
        diagnostics={**dict(result.diagnostics), **{f"entity_{k}": v for k, v in entity_counts.items()}},
    )


async def _ingest_claim(
    connection: AsyncConnection,
    *,
    user_id: str,
    scope_path: str,
    turn: TurnInput,
    claim: ExtractedClaim,
    extractor_version: str,
    embedder: Embedder | None,
    adjudicator: RelationAdjudicator | None,
    entity_adjudicator: entities.EntityAdjudicator | None,
    clock_tick: ClockTick,
    schema_name: str,
    language: str | None,
    similarity_floor: float | None,
    include_current_self_preferences: bool,
    preference_offers: Sequence[PreferenceOffer],
    contextual_preference_extraction: bool,
    claim_index: int,
    precomputed_vectors: Mapping[str, tuple[float, ...]] | None = None,
) -> tuple[ClaimOutcome, dict[str, int]]:
    """One claim, end to end. Every refusal returns a typed outcome, never an exception to interpret.

    The second element is the entity-resolution tally (stage -> count), which the report carries so a deployment can
    see whether its mentions converge without logging a single label.
    """
    verdict = grounding.ground_text(
        claim.content,
        claim.verbatim_quote,
        ((turn.content, turn.role),),
        declared_specifics=claim.specifics,
    )
    if not verdict.grounded:
        return ClaimOutcome("rejected", verdict.code or "grounding_failed"), {}

    # 2. Authority: a claim is as authoritative as its weakest support. A turn's role decides it, structurally.
    candidate_authority = authority.rank_for("turn", turn.role)

    # 3. Temporal bounds: validated against the turn's own instant, never parsed here.
    try:
        bounds = temporal.resolve_claim_bounds(
            claim.temporal, occurred_at=turn.occurred_at, assertion_mode=claim.assertion_mode
        )
    except temporal.TemporalError as error:
        return ClaimOutcome("rejected", error.code), {}

    # 4. The soft slot, normalized once so the exclusion key and the write agree.
    try:
        semantic_slot = slots.normalize_slot(claim.semantic_slot)
    except slots.SlotError as error:
        return ClaimOutcome("rejected", error.code), {}

    embedding: Sequence[float] | None = None
    mention_embeddings: dict[str, tuple[float, ...]] = {}
    if embedder is not None:
        labels = list(dict.fromkeys(mention.label for mention in claim.entities))
        if (
            precomputed_vectors
            and claim.content in precomputed_vectors
            and all(label in precomputed_vectors for label in labels)
        ):
            embedding = precomputed_vectors[claim.content]
            mention_embeddings = {label: precomputed_vectors[label] for label in labels}
        else:
            vectors = await embedder.embed([claim.content, *labels])
            embedding = tuple(vectors[0])
            mention_embeddings = {label: tuple(vector) for label, vector in zip(labels, vectors[1:], strict=True)}

    # 4b. Entity resolution: every mention is resolved to one identity, or created, or left unresolved when
    # two candidates tie. This is what makes a later mention of the same thing land on the same row instead of
    # minting a second one; an ambiguity is reported, never guessed, so two people called "Sara" do not merge.
    batch = await _resolve_entities_batch(
        connection,
        user_id=user_id,
        scope_path=scope_path,
        claim=claim,
        schema_name=schema_name,
        embedder=embedder,
        mention_embeddings=mention_embeddings,
        adjudicator=entity_adjudicator,
    )
    subject_key, subject_entity_id, entity_outcomes = (
        batch.subject_key,
        batch.subject_entity_id,
        batch.counts,
    )

    # 5. An opt-in contextual target is an exact, server-owned version. The offered literal is never used as
    # evidence, and a stale or ambiguous handle refuses the claim before ordinary relation recall can redirect it.
    contextual_preference = (
        contextual_preference_extraction
        and claim.kind == "claim"
        and claim.um_facet == "preference"
        and claim.single_valued
        and claim.assertion_mode == "asserted"
        and claim.temporal.end is None
        and claim.subject_mention is None
    )
    contextual_alias: tuple[Literal["update", "correction", "duplicate"], str, datetime] | None = None
    exact_target: conflict.Neighbour | None = None
    if claim.preference_target is not None:
        if not contextual_preference or turn.role != "user" or claim.content != claim.verbatim_quote:
            return ClaimOutcome("rejected", "contextual_target_subject_invalid"), entity_outcomes
        try:
            offer = contextual.target_offer(
                claim,
                claim_index=claim_index,
                offers=preference_offers,
                target=claim.preference_target,
                user_id=user_id,
                scope_path=scope_path,
            )
        except contextual.ContextualTargetError as error:
            return ClaimOutcome("rejected", error.code), entity_outcomes
        assert offer is not None
        exact_target = await conflict.recall_exact_neighbour(
            connection,
            user_id=user_id,
            subject_key=subject_key,
            scope_path=scope_path,
            version_id=offer.version_id,
            preference_at=(turn.occurred_at, clock_tick.instant),
            schema_name=schema_name,
        )
        if exact_target is None or (exact_target.preference_slot, exact_target.content) != (offer.slot, offer.literal):
            return ClaimOutcome("conflict", "contextual_target_stale"), entity_outcomes
        if claim.preference_target.relation in ("update", "correction", "duplicate"):
            contextual_alias = (claim.preference_target.relation, exact_target.version_id, turn.occurred_at)
    elif contextual_preference:
        if turn.role != "user":
            return ClaimOutcome("rejected", "contextual_target_subject_invalid"), entity_outcomes
        if semantic_slot is not None and await conflict.current_slot_occupied(
            connection,
            user_id=user_id,
            subject_key=subject_key,
            scope_path=scope_path,
            semantic_slot=semantic_slot,
            valid_from=bounds.start or turn.occurred_at,
            schema_name=schema_name,
        ):
            return ClaimOutcome("conflict", "contextual_target_required"), entity_outcomes

    # 6. Embedding, when the deployment has one. Computed before the conflict recall so the recall can use it.
    # 7. Three-stage conflict resolution: recall, adjudicate, decide.
    preference_recall = (
        not contextual_preference_extraction
        and include_current_self_preferences
        and adjudicator is not None
        and turn.role == "user"
        and claim.kind == "claim"
        and claim.um_facet == "preference"
        and claim.assertion_mode == "asserted"
        and claim.single_valued
        and semantic_slot is not None
        and claim.subject_mention is None
        and subject_key == "self"
        and bounds.end is None
    )
    if exact_target is not None and claim.preference_target is not None:
        neighbours = (exact_target,)
        proposals = (AdjudicatedRelation(exact_target.version_id, claim.preference_target.relation),)
    elif contextual_preference:
        neighbours, proposals = (), ()
    else:
        neighbours = await conflict.recall_neighbours(
            connection,
            user_id=user_id,
            subject_key=subject_key,
            scope_path=scope_path,
            embedding=embedding,
            embedding_model=embedder.model if (embedder is not None and embedding is not None) else None,
            content=claim.content,
            semantic_slot=semantic_slot,
            similarity_floor=similarity_floor,
            schema_name=schema_name,
            preference_at=(turn.occurred_at, clock_tick.instant) if preference_recall else None,
        )
        proposals = await conflict.adjudicate(
            claim, neighbours, adjudicator, language=language, occurred_at=turn.occurred_at
        )
    resolution = conflict.commit_strategy(claim, candidate_authority, proposals, neighbours)

    single_valued = claim.single_valued or resolution.strategy in ("reinforce", "supersede")
    candidate = CandidateVersionInput(
        version_id=_new_id("v"),
        memory_key=_new_id("mk"),
        user_id=user_id,
        scope_path=scope_path,
        kind=claim.kind,
        subject_key=subject_key,
        subject_entity_id=subject_entity_id,
        predicate_key="statement",
        semantic_slot=semantic_slot,
        cardinality_hint=claim.cardinality,
        um_facet=claim.um_facet,
        single_valued=single_valued,
        content=claim.content,
        valid_from=bounds.start or turn.occurred_at,
        valid_until=bounds.end,
        layer="semantic",
        valid_from_basis=bounds.basis,
        assertion_mode=claim.assertion_mode,
        confidence=claim.confidence,
        extractor_version=extractor_version,
        evidence=(EvidenceInput(turn_id=turn.turn_id, evidence_span=claim.verbatim_quote, evidence_role=turn.role),),
    )
    if resolution.strategy == "quarantine":
        # A weaker-authority claim cannot supersede a higher-authority belief, but it is still staged as a
        # contested candidate with an explicit memory_conflict and contradicts link so the disagreement is auditable.
        version_id: str | None = None
        if resolution.existing_id is not None:
            await stage_candidate(connection, candidate, initial_status="conflict_pending", schema_name=schema_name)
            await record_decision(
                connection,
                user_id=user_id,
                candidate_version_id=candidate.version_id,
                decision=GateDecision("hold", resolution.reason_code, ("conflict",), "conflict_pending"),
                existing_version_id=resolution.existing_id,
                decided_by="semantic-ingestor",
                schema_name=schema_name,
            )
            await _open_conflict(
                connection,
                user_id=user_id,
                candidate_id=candidate.version_id,
                existing_id=resolution.existing_id,
                schema_name=schema_name,
            )
            version_id = candidate.version_id
        await _persist_claim_provenance_and_mentions(
            connection,
            user_id=user_id,
            schema_name=schema_name,
            version_id=version_id,
            batch=batch,
        )
        return (
            ClaimOutcome(
                "quarantined",
                resolution.reason_code,
                version_id=version_id,
                existing_version_id=resolution.existing_id,
            ),
            entity_outcomes,
        )
    if resolution.strategy == "open_conflict" and resolution.existing_id is not None:
        # A contradiction is **staged**, not written active. Two overlapping single-valued actives are unrepresentable
        # (the GiST exclusion), and letting the gate supersede would destroy one side of a disagreement the engine
        # cannot adjudicate. `contested` is the lifecycle the schema already has for exactly this (migration 7), and
        # `channel_of` routes it to `conflicts`, so neither side is presented as a fact while the disagreement is open.
        # Both facts survive: the existing belief is untouched, and the new one waits for adjudication.
        await stage_candidate(connection, candidate, initial_status="conflict_pending", schema_name=schema_name)
        await record_decision(
            connection,
            user_id=user_id,
            candidate_version_id=candidate.version_id,
            decision=GateDecision("hold", resolution.reason_code, ("conflict",), "conflict_pending"),
            existing_version_id=resolution.existing_id,
            decided_by="semantic-ingestor",
            schema_name=schema_name,
        )
        await _open_conflict(
            connection,
            user_id=user_id,
            candidate_id=candidate.version_id,
            existing_id=resolution.existing_id,
            schema_name=schema_name,
        )
        await _persist_claim_provenance_and_mentions(
            connection,
            user_id=user_id,
            schema_name=schema_name,
            version_id=candidate.version_id,
            batch=batch,
        )
        return (
            ClaimOutcome(
                "conflict",
                resolution.reason_code,
                version_id=candidate.version_id,
                existing_version_id=resolution.existing_id,
            ),
            entity_outcomes,
        )

    # A model-confirmed update/correction/duplicate across differing slot names must close the exact target it saw.
    alias_target = None
    if resolution.relation in ("correction", "update", "duplicate"):
        for neighbour in neighbours:
            target_slot = neighbour.preference_slot or neighbour.semantic_slot
            if neighbour.version_id == resolution.existing_id and target_slot not in (None, semantic_slot):
                alias_target = (resolution.relation, neighbour.version_id, turn.occurred_at)
                break
    applied = await apply_candidate(
        connection,
        candidate,
        evidence_turns=((turn.role, turn.content),),
        clock_tick=clock_tick,
        schema_name=schema_name,
        embedding=embedding,
        embedding_model=embedder.model if embedder is not None else DEFAULT_EMBEDDING_MODEL,
        decided_by="semantic-ingestor",
        adjudicated_alias=alias_target or contextual_alias,
        contextual_initial=contextual_preference and exact_target is None,
        contextual_target=contextual_alias is not None,
    )
    if applied.decision.decision != "accept":
        await _persist_claim_provenance_and_mentions(
            connection,
            user_id=user_id,
            schema_name=schema_name,
            version_id=candidate.version_id,
            batch=batch,
        )
        refused: Outcome = (
            "conflict"
            if applied.decision.decision == "hold"
            and (alias_target is not None or contextual_alias is not None or applied.supersession is not None)
            else "rejected"
        )
        return ClaimOutcome(refused, applied.decision.reason_code, version_id=candidate.version_id), entity_outcomes
    persisted_version_id = (
        applied.committed.version_id
        if applied.committed is not None
        else (
            applied.supersession.inserted_version_id
            if applied.supersession is not None
            else applied.existing_version_id
        )
    )
    await _persist_claim_provenance_and_mentions(
        connection,
        user_id=user_id,
        schema_name=schema_name,
        version_id=persisted_version_id,
        batch=batch,
    )
    outcome: Outcome = "written"
    reason = applied.decision.reason_code
    revision = applied.supersession
    if applied.decision.reason_code == "reinforce_duplicate":
        outcome = "reinforced"
        if resolution.strategy == "reinforce":
            reason = resolution.reason_code
    elif revision and (revision.closed_version_ids or revision.deleted_version_ids):
        outcome = "superseded"
        if resolution.strategy == "supersede":
            reason = resolution.reason_code
    elif resolution.strategy == "insert":
        reason = resolution.reason_code
    return (
        ClaimOutcome(
            outcome,
            reason,
            version_id=persisted_version_id,
            existing_version_id=applied.existing_version_id,
        ),
        entity_outcomes,
    )


async def _open_conflict(
    connection: AsyncConnection, *, user_id: str, candidate_id: str, existing_id: str, schema_name: str
) -> None:
    """Record the contradiction as a ``contradicts`` association between the two beliefs.

    Written in the same shape ``api.handlers.link`` writes, so the association cap, the composite tenant foreign keys
    and ``grounded_endpoint_protected`` apply unchanged. ``origin = 'tier_c'`` is the honest value: the engine's
    semantic pipeline *adjudicated* the relation rather than a Tier B caller believing it, and it is the value the read
    path's ``open_contradiction`` rule accepts (``V2-D48`` C-P4), so the edge both records the disagreement and routes
    it to the `conflicts` channel.
    """
    from uuid import uuid4

    assoc_id = f"assoc_{uuid4().hex}"
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL(
                "INSERT INTO {a} (id, user_id, from_id, to_id, type, weight, created_by, origin) "
                "VALUES (%s, %s, %s, %s, 'contradicts', 1.0, %s, 'tier_c') "
                "ON CONFLICT (user_id, from_id, to_id, type) DO NOTHING RETURNING id"
            ).format(a=sql.Identifier(schema_name, "association")),
            (assoc_id, user_id, candidate_id, existing_id, user_id),
        )
        inserted = await cursor.fetchone()
    if inserted is not None:
        await record_artifact_provenance(
            connection,
            user_id=user_id,
            artifact_kind="association",
            artifact_id=str(inserted[0]),
            origin_kind="evidence_version",
            source_version_ids=(candidate_id,),
            created_by="semantic-ingestor",
            schema_name=schema_name,
        )


@dataclass(frozen=True, slots=True)
class _EntityResolutionBatch:
    subject_key: str
    subject_entity_id: str | None
    counts: dict[str, int]
    created_entities: tuple[tuple[str, tuple[str, ...]], ...]
    resolved_mentions: tuple[tuple[str, ResolutionStage], ...]


async def _persist_claim_provenance_and_mentions(
    connection: AsyncConnection,
    *,
    user_id: str,
    schema_name: str,
    version_id: str | None,
    batch: _EntityResolutionBatch,
) -> None:
    version_exists = False
    if version_id is not None:
        async with connection.cursor(row_factory=tuple_row) as cursor:
            await cursor.execute(
                sql.SQL("SELECT 1 FROM {v} WHERE user_id = %s AND id = %s").format(
                    v=sql.Identifier(schema_name, "memory_version")
                ),
                (user_id, version_id),
            )
            version_exists = await cursor.fetchone() is not None
    if version_exists and version_id is not None:
        for entity_id, aliases in batch.created_entities:
            await record_entity_provenance(
                connection,
                user_id=user_id,
                entity_id=entity_id,
                aliases=aliases,
                origin_kind="evidence_version",
                source_version_ids=(version_id,),
                created_by="semantic-ingestor",
                schema_name=schema_name,
            )
        recorded_entities: set[str] = set()
        for entity_id, stage in batch.resolved_mentions:
            recorded_entities.add(entity_id)
            await record_entity_mention(
                connection,
                user_id=user_id,
                version_id=version_id,
                entity_id=entity_id,
                resolution_stage=stage,
                schema_name=schema_name,
            )
        if batch.subject_entity_id is not None and batch.subject_entity_id not in recorded_entities:
            await record_entity_mention(
                connection,
                user_id=user_id,
                version_id=version_id,
                entity_id=batch.subject_entity_id,
                resolution_stage="subject",
                schema_name=schema_name,
            )
        return

    for entity_id, aliases in batch.created_entities:
        await record_entity_provenance(
            connection,
            user_id=user_id,
            entity_id=entity_id,
            aliases=aliases,
            origin_kind="tier_c_call",
            created_by="semantic-ingestor",
            schema_name=schema_name,
        )


async def _resolve_entities_batch(
    connection: AsyncConnection,
    *,
    user_id: str,
    scope_path: str,
    claim: ExtractedClaim,
    schema_name: str,
    embedder: Embedder | None = None,
    mention_embeddings: Mapping[str, tuple[float, ...]] | None = None,
    adjudicator: entities.EntityAdjudicator | None = None,
) -> _EntityResolutionBatch:
    """Resolve every mention, create unknown ones, and return batch metadata for mention/provenance recording."""
    counts: dict[str, int] = {}
    subject_key, subject_entity_id = "self", None
    cache: dict[str, entities.ResolutionOutcome] = {}
    created_entities: list[tuple[str, tuple[str, ...]]] = []
    mentions_by_entity: dict[str, ResolutionStage] = {}
    mention_embeddings = mention_embeddings or {}
    for mention in claim.entities:
        outcome = cache.get(mention.label)
        if outcome is None:
            outcome = await entities.resolve_mention(
                connection,
                user_id=user_id,
                scope_path=scope_path,
                label=mention.label,
                embedding=mention_embeddings.get(mention.label),
                embedding_model=embedder.model if embedder is not None else None,
                adjudicator=adjudicator,
                context=claim.content,
                schema_name=schema_name,
            )
            if outcome.stage == "created":
                created = await entities.create_entity(
                    connection,
                    user_id=user_id,
                    scope_path=scope_path,
                    label=mention.label,
                    entity_type=mention.entity_type or "thing",
                    embedding=mention_embeddings.get(mention.label),
                    embedding_model=embedder.model if embedder is not None else None,
                    schema_name=schema_name,
                    origin="mention",
                    record_provenance=False,
                )
                created_entities.append((created, ()))
                outcome = entities.ResolutionOutcome(mention.label, "created", created, mention_stage="created")
            cache[mention.label] = outcome
        counts[outcome.stage] = counts.get(outcome.stage, 0) + 1
        if outcome.entity_id is not None and outcome.entity_id not in mentions_by_entity:
            mentions_by_entity[outcome.entity_id] = outcome.mention_stage or "exact"
        if outcome.resolved and claim.subject_mention is not None and mention.label == claim.subject_mention:
            subject_key, subject_entity_id = str(outcome.entity_id), outcome.entity_id
        elif outcome.resolved and claim.subject_mention is None and mention.entity_id is not None:
            counts["extractor_supplied_id"] = counts.get("extractor_supplied_id", 0) + 1
    # Never attribute an unresolved third-party subject claim to the speaker ("self").
    if claim.subject_mention is not None and subject_entity_id is None:
        subject_key = f"unresolved:{entities.normalize_label(claim.subject_mention)}"
    return _EntityResolutionBatch(
        subject_key=subject_key,
        subject_entity_id=subject_entity_id,
        counts=counts,
        created_entities=tuple(created_entities),
        resolved_mentions=tuple(mentions_by_entity.items()),
    )


def _new_id(prefix: str) -> str:
    """A fresh opaque id, prefixed so a log line can name the kind without naming the content."""
    from uuid import uuid4

    return f"{prefix}_{uuid4().hex}"


__all__ = [
    "ClaimOutcome",
    "EpisodeWriter",
    "apply_extraction",
    "IngestionError",
    "IngestionReport",
    "Outcome",
    "ingest_turn",
]

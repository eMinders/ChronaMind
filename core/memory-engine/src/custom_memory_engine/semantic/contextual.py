"""Opt-in contextual preference offers and exact target validation."""

from __future__ import annotations

import secrets
from collections.abc import Sequence
from datetime import datetime

from psycopg import AsyncConnection, sql
from psycopg.rows import tuple_row

from custom_memory_engine.semantic.contracts import ExtractedClaim, PreferenceOffer, PreferenceTarget
from custom_memory_engine.semantic.slots import SlotError, normalize_slot

PREFERENCE_OFFER_LIMIT = 3


class ContextualTargetError(ValueError):
    """A static refusal for a malformed, ambiguous, or stale model-selected offer."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def target_offer(
    claim: ExtractedClaim,
    *,
    claim_index: int,
    offers: Sequence[PreferenceOffer],
    target: PreferenceTarget | None,
    user_id: str,
    scope_path: str,
) -> PreferenceOffer | None:
    """Validate the model selection against the server-owned offer page and the grounded claim."""
    if target is None:
        return None
    if target.claim_index != claim_index:
        raise ContextualTargetError("contextual_target_index_mismatch")
    matches = [offer for offer in offers if offer.handle == target.handle]
    if len(matches) != 1:
        raise ContextualTargetError("contextual_target_handle_invalid")
    offer = matches[0]
    if offer.scope_path != scope_path:
        raise ContextualTargetError("contextual_target_scope_mismatch")
    if not user_id.strip() or claim.subject_mention is not None or claim.um_facet != "preference":
        raise ContextualTargetError("contextual_target_subject_invalid")
    if claim.assertion_mode != "asserted" or not claim.single_valued or claim.temporal.end is not None:
        raise ContextualTargetError("contextual_target_temporal_invalid")
    try:
        slot = normalize_slot(claim.semantic_slot)
    except SlotError:
        raise ContextualTargetError("contextual_target_slot_invalid") from None
    if slot is None or not offer.slot.strip():
        raise ContextualTargetError("contextual_target_slot_invalid")
    if slot != offer.slot:
        raise ContextualTargetError("contextual_target_slot_mismatch")
    if target.relation not in {"duplicate", "update", "correction", "contradiction"}:
        raise ContextualTargetError("contextual_target_relation_invalid")
    return offer


async def load_current_preference_offers(
    connection: AsyncConnection,
    *,
    user_id: str,
    scope_path: str,
    event_at: datetime,
    belief_at: datetime | None = None,
    schema_name: str = "cme_engine",
) -> tuple[PreferenceOffer, ...]:
    """Read a bounded, same-scope page of current self preferences for one extraction request.

    The literal is context for the model only. The write path re-reads the exact version and grounds the new claim
    against the turn, so a model cannot manufacture a claim from an offered literal or redirect a handle.
    """
    versions = sql.Identifier(schema_name, "memory_version")
    evidence = sql.Identifier(schema_name, "memory_evidence")
    turns = sql.Identifier(schema_name, "turn")
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL(
                "SELECT m.id, m.semantic_slot, m.content "
                "FROM {versions} AS m "
                "WHERE m.user_id = %s AND m.scope_path = %s AND m.subject_key = 'self' "
                "AND m.kind = 'claim' AND m.predicate_key = 'statement' AND m.um_facet = 'preference' "
                "AND m.semantic_slot IS NOT NULL AND m.cardinality_hint = 'single' "
                "AND m.single_valued AND m.status = 'active' AND m.lifecycle = 'asserted' "
                "AND m.assertion_mode = 'asserted' AND upper_inf(m.recorded_range) "
                "AND m.event_range @> %s "
                "AND m.recorded_range @> COALESCE(%s::timestamptz, pg_catalog.clock_timestamp()) "
                "AND EXISTS (SELECT 1 FROM {evidence} AS e JOIN {turns} AS t "
                "ON t.id = e.turn_id AND t.user_id = e.user_id "
                "WHERE e.version_id = m.id AND e.user_id = m.user_id "
                "AND e.source_type = 'turn' AND t.role = 'user') "
                "ORDER BY lower(m.recorded_range) DESC, m.id LIMIT %s"
            ).format(versions=versions, evidence=evidence, turns=turns),
            (user_id, scope_path, event_at, belief_at, PREFERENCE_OFFER_LIMIT),
        )
        rows = await cursor.fetchall()
    return tuple(
        PreferenceOffer(
            handle=secrets.token_hex(8),
            version_id=str(version_id),
            slot=str(slot),
            literal=str(literal),
            scope_path=scope_path,
        )
        for version_id, slot, literal in rows
    )


__all__ = ["ContextualTargetError", "PREFERENCE_OFFER_LIMIT", "load_current_preference_offers", "target_offer"]

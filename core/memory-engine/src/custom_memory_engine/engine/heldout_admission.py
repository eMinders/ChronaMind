"""Verify a typed abstraction against grounded later observations, in its caller's transaction."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC
from typing import TYPE_CHECKING

from psycopg import AsyncConnection, sql
from psycopg.rows import tuple_row
from pydantic import ValidationError
from scipy.stats import binom

from custom_memory_engine.api.facet_predicate import SLOTS, FacetPredicate, read_observation
from custom_memory_engine.api.relation_predicate import RelationPredicate
from custom_memory_engine.scope.access import ReadSet, row_visible
from custom_memory_engine.soundness.admission import (
    DEFAULT_TAU_CONFIDENCE,
    DEFAULT_TAU_COVERAGE,
    TAIL_PROBABILITY,
    cp_upper,
)
from custom_memory_engine.soundness.blocks import block_history, week_fingerprint

if TYPE_CHECKING:
    from custom_memory_engine.engine.verification import SplitWindow, VerificationError


def _refuse(code: str) -> VerificationError:
    from custom_memory_engine.engine.verification import VerificationError

    return VerificationError(code)


def _predicate(slot: str, facet: str | None, content: str) -> RelationPredicate | FacetPredicate:
    try:
        if slot == "recurring_relation" and facet is None:
            relation = RelationPredicate.model_validate_json(content)
            if relation.statement == content:
                return relation
        if facet and isinstance(slot, str):
            parts = slot.split(".")
            if len(parts) == 3:
                predicate = FacetPredicate.model_validate(dict(zip(("facet", "slot", "value"), parts, strict=True)))
                if predicate.facet == facet and predicate.statement == content:
                    return predicate
    except ValidationError:
        pass
    raise _refuse("verification_predicate_invalid")


def _interpret(predicate: FacetPredicate | RelationPredicate, text: str) -> tuple[str, bool, bool | None]:
    """Read applicability and the actual outcome independently. None denotes an unobserved outcome."""
    if isinstance(predicate, FacetPredicate):
        item = read_observation("", "", text)
        if item is None or item.value is None:
            return "undetermined", item is not None and item.slot == predicate.slot, None
        observed = item.value == predicate.value
        if item.slot != predicate.slot:
            # Only choices in the same action vocabulary measure the same binary endpoint.
            comparable = SLOTS[item.slot][1] == SLOTS[predicate.slot][1]
            return "outside", False, observed if comparable else None
        return ("support" if observed else "counter"), True, observed
    result = predicate.observation(text)
    if result is not None:
        return result, True, None if result == "undetermined" else result == "support"
    # Require a complete, interpretable relation with the same outcome in another context.
    context, sep, _ = text.removeprefix("When ").partition(", ")
    if sep and 0 < len(context) <= 512 and context == context.strip() and context != predicate.context:
        other = RelationPredicate(context=context, outcome=predicate.outcome)
        verdict = other.observation(text)
        if verdict in ("support", "counter"):
            return "outside", False, verdict == "support"
    return "undetermined", text.startswith(f"When {predicate.context}, "), None


def _reference_p_value(blocks: dict[tuple[int, int], list[tuple[bool, bool]]]) -> float:
    """Test accuracy over majority and the paired, whole-week label permutation null.

    Pair equal-sized weeks by their forecast vectors alone, breaking ties chronologically. Swapping
    the complete outcome vectors preserves marginal prevalence and within-week dependence. Each non-tied
    pair's sign reverses under its swap, giving the exact one-sided binomial tail for the number of wins.
    """
    total = sum(map(len, blocks.values()))
    positives = sum(y for rows in blocks.values() for _, y in rows)
    matches = sum(p == y for rows in blocks.values() for p, y in rows)
    if matches <= max(positives, total - positives):
        raise _refuse("verification_majority_baseline_unmet")
    strata: dict[int, list[list[tuple[bool, bool]]]] = defaultdict(list)
    for week in sorted(blocks):
        strata[len(blocks[week])].append(blocks[week])
    wins = losses = 0
    for weeks in strata.values():
        weeks.sort(key=lambda rows: tuple(p for p, _ in rows))
        for i in range(len(weeks) // 2):
            delta = sum((p - q) * (y - z) for (p, y), (q, z) in zip(weeks[i], weeks[-1 - i], strict=True))
            wins += delta > 0
            losses += delta < 0
    n = wins + losses
    return float(binom.sf(wins - 1, n, 0.5)) if n else 1.0


async def evaluate_heldout(
    connection: AsyncConnection,
    *,
    user_id: str,
    artifact_id: str,
    support_ids: tuple[str, ...],
    held_out_ids: tuple[str, ...],
    control_ids: tuple[str, ...],
    support_window: SplitWindow,
    held_out_window: SplitWindow,
    read_set: ReadSet | None,
    schema_name: str,
    family_size_bound: int,
    expected_blocks: tuple[int, int] | None = None,
    expected_block_history: str | None = None,
) -> float:
    """Return a lower bound over UTC weeks. The trusted scheduler supplies its persisted per-owner job cap.

    Each reserved job tests one immutable target. Retries reuse that reservation, so the cap bounds the
    family of candidates tested for this owner in this queue. The public caller cannot declare this bound.
    """
    if type(family_size_bound) is not int or family_size_bound < 1:
        raise _refuse("verification_family_bound_invalid")
    family_alpha = 0.05 / family_size_bound  # Sufficient first Holm step for every candidate in the family.
    split = (support_ids, held_out_ids, control_ids)
    if any(not isinstance(ids, tuple) or not ids for ids in split) or any(
        not isinstance(item, str) or not item.strip() or "\x00" in item for ids in split for item in ids
    ):
        raise _refuse("verification_split_ids_invalid")
    groups = {identifier: group for group, ids in enumerate(split) for identifier in ids}
    if len(groups) != sum(map(len, split)):
        raise _refuse("verification_split_ids_invalid")
    if support_window.end > held_out_window.start:
        raise _refuse("verification_split_order_invalid")
    versions = sql.Identifier(schema_name, "memory_version")
    clock = sql.Identifier(schema_name, "clock_now")
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL("""SELECT scope_path, visibility, semantic_slot, um_facet, content, {clock}() FROM {v}
            WHERE user_id = %s AND id = %s AND kind = 'abstraction' AND lifecycle = 'inferred'
            AND status = 'active' AND event_range @> {clock}() AND recorded_range @> {clock}()""").format(
                v=versions, clock=clock
            ),
            (user_id, artifact_id),
        )
        target = await cursor.fetchone()
        if target is None or (read_set is not None and not row_visible(read_set, target[0], target[1])):
            raise _refuse("verification_target_not_readable")
        scope, _, slot, facet, content, now = target
        if held_out_window.end > now:
            raise _refuse("verification_window_incomplete")
        predicate = _predicate(slot, facet, content)
        await cursor.execute(
            sql.SQL("SELECT source_version_id FROM {} WHERE user_id = %s AND derived_version_id = %s").format(
                sql.Identifier(schema_name, "memory_derivation")
            ),
            (user_id, artifact_id),
        )
        if {row[0] for row in await cursor.fetchall()} != set(support_ids):
            raise _refuse("verification_support_mismatch")
        # Include every visible, grounded observation in the later window to detect an omitted failure.
        await cursor.execute(
            sql.SQL("""SELECT v.id, v.visibility, v.content, t.id, t.session_id, t.occurred_at, t.role, t.content
            FROM {v} v JOIN {e} e ON (v.user_id,v.id) = (e.user_id,e.version_id)
            LEFT JOIN {t} t ON (e.user_id,e.turn_id) = (t.user_id,t.id)
            WHERE v.user_id = %s AND v.scope_path = %s AND v.kind IN ('claim','episode')
              AND v.lifecycle IN ('observed','asserted') AND v.status = 'active' AND v.assertion_mode = 'asserted'
              AND v.event_range @> {clock}() AND v.recorded_range @> {clock}()
              AND (v.id = ANY(%s) OR (t.role = 'user' AND (t.occurred_at <@ tstzrange(%s,%s,'[)')
                   OR t.occurred_at <@ tstzrange(%s,%s,'[)')))) ORDER BY t.occurred_at, t.id, v.id""").format(
                v=versions,
                e=sql.Identifier(schema_name, "memory_evidence"),
                t=sql.Identifier(schema_name, "turn"),
                clock=clock,
            ),
            (
                user_id,
                scope,
                list(groups),
                support_window.start,
                support_window.end,
                held_out_window.start,
                held_out_window.end,
            ),
        )
        rows = await cursor.fetchall()
    seen: set[str] = set()
    turns: set[str] = set()
    sessions: dict[str, int] = {}
    session_weeks: dict[str, tuple[int, int]] = {}
    week_ids: dict[tuple[int, int], list[str]] = defaultdict(list)
    weeks: dict[tuple[int, int], set[str]] = {}
    reference_blocks: dict[tuple[int, int], list[tuple[bool, bool]]] = defaultdict(list)
    unknown_count = 0
    discovery_weeks: set[tuple[int, int]] = set()
    for identifier, visibility, text, turn, session, instant, role, utterance in rows:
        if read_set is not None and not row_visible(read_set, scope, visibility):
            continue
        if identifier not in groups:
            if support_window.start <= instant < support_window.end:
                if sessions.setdefault(session, 0) != 0:
                    raise _refuse("verification_witness_invalid")
                discovery_weeks.add(instant.astimezone(UTC).isocalendar()[:2])
                continue
            raise _refuse("verification_slice_incomplete")
        group = groups[identifier]
        if (
            not turn
            or role != "user"
            or identifier in seen
            or turn in turns
            or sessions.setdefault(session, group) != group
        ):
            raise _refuse("verification_witness_invalid")
        seen.add(identifier)
        turns.add(turn)
        window = support_window if group == 0 else held_out_window
        if not window.start <= instant < window.end:
            raise _refuse("verification_witness_outside_window")
        week = instant.astimezone(UTC).isocalendar()[:2]
        if text != utterance:
            # Alternative facet renderings must identify the same slot AND choice, including on controls.
            item = read_observation(identifier, scope, text) if isinstance(predicate, FacetPredicate) else None
            if item is None or item != read_observation(identifier, scope, utterance):
                raise _refuse("verification_witness_mismatch")
        if group == 0:
            discovery_weeks.add(week)
            continue
        state, predicts, observed = _interpret(predicate, utterance)
        if group == 2 and (state != "outside" or observed is None):
            raise _refuse("verification_control_invalid")
        # Complete a missing held-out label against the forecast. Flipping any such label can only
        # improve the forecast's margin against either constant, and against any label-vector swap.
        reference_blocks[week].append((predicts, observed if observed is not None else not predicts))
        if week == now.astimezone(UTC).isocalendar()[:2]:
            raise _refuse("verification_window_incomplete")
        if session_weeks.setdefault(session, week) != week:
            raise _refuse("verification_session_spans_blocks")
        if group == 2:
            continue
        if state == "outside":
            state = "undetermined"
        unknown_count += state == "undetermined"
        week_ids[week].append(identifier)
        weeks.setdefault(week, set()).add(state)
    if discovery_weeks.intersection(reference_blocks):
        raise _refuse("verification_discovery_block_overlap")
    if seen != groups.keys():
        raise _refuse("verification_artifact_unreadable")
    completed = len(weeks)
    failed = sum(states != {"support"} for states in weeks.values())
    if expected_blocks is not None and (
        not isinstance(expected_blocks, tuple)
        or any(type(value) is not int for value in expected_blocks)
        or expected_blocks != (completed, failed)
    ):
        raise _refuse("verification_block_count_mismatch")
    if expected_block_history is not None and expected_block_history != block_history(
        (week_fingerprint(week, week_ids[week]), weeks[week] != {"support"}) for week in sorted(weeks)
    ):
        raise _refuse("verification_block_history_mismatch")
    determined = sum("undetermined" not in states for states in weeks.values())
    coverage = min(determined / completed, 1 - unknown_count / len(held_out_ids))
    if coverage < DEFAULT_TAU_COVERAGE:
        raise _refuse("admission_bound_unmet")
    tail = TAIL_PROBABILITY / (completed * (completed + 1)) if expected_block_history is not None else TAIL_PROBABILITY
    lower = 1 - cp_upper(failed, completed, tail_probability=min(tail, family_alpha))
    if lower < DEFAULT_TAU_CONFIDENCE:
        raise _refuse("admission_bound_unmet")
    if _reference_p_value(reference_blocks) > family_alpha:
        raise _refuse("verification_block_null_unmet")
    return lower

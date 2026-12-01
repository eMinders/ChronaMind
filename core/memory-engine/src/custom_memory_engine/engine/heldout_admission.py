"""Verify a typed abstraction against grounded later observations, in its caller's transaction."""

from __future__ import annotations

from datetime import UTC
from typing import TYPE_CHECKING

from psycopg import AsyncConnection, sql
from psycopg.rows import tuple_row
from pydantic import ValidationError

from custom_memory_engine.api.facet_predicate import FacetPredicate, read_observation
from custom_memory_engine.api.relation_predicate import RelationPredicate
from custom_memory_engine.scope.access import ReadSet, row_visible
from custom_memory_engine.soundness.admission import (
    DEFAULT_TAU_CONFIDENCE,
    DEFAULT_TAU_COVERAGE,
    TAIL_PROBABILITY,
    cp_upper,
)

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


def _interpret(predicate: FacetPredicate | RelationPredicate, text: str) -> str:
    if isinstance(predicate, FacetPredicate):
        item = read_observation("", "", text)
        if item is None or item.value is None:
            return "undetermined"
        if item.slot != predicate.slot:
            return "outside"
        return "support" if item.value == predicate.value else "counter"
    result = predicate.observation(text)
    if result is not None:
        return result
    # Require a complete, interpretable relation with the same outcome in another context.
    context, sep, _ = text.removeprefix("When ").partition(", ")
    if sep and 0 < len(context) <= 512 and context == context.strip() and context != predicate.context:
        other = RelationPredicate(context=context, outcome=predicate.outcome)
        if other.observation(text) in ("support", "counter"):
            return "outside"
    return "undetermined"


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
    expected_blocks: tuple[int, int] | None = None,
) -> float:
    """Return a lower bound over UTC calendar weeks. Any unknown or counter fails its week."""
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
                   OR t.occurred_at <@ tstzrange(%s,%s,'[)'))))""").format(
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
        # Holm's first step is sufficient without other p-values. Count the entire observable tenant family,
        # including retired candidates. Deleted and never-persisted candidates require a durable run registry.
        await cursor.execute(
            sql.SQL(
                "SELECT count(*) FROM {} WHERE user_id = %s AND kind = 'abstraction' AND method_id IS NOT NULL"
            ).format(versions),
            (user_id,),
        )
        family = await cursor.fetchone()
    seen: set[str] = set()
    turns: set[str] = set()
    sessions: dict[str, int] = {}
    session_weeks: dict[str, tuple[int, int]] = {}
    weeks: dict[tuple[int, int], set[str]] = {}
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
        state = _interpret(predicate, utterance)
        if group == 2:
            if state != "outside":
                raise _refuse("verification_control_invalid")
            continue
        if week == now.astimezone(UTC).isocalendar()[:2]:
            raise _refuse("verification_window_incomplete")
        if session_weeks.setdefault(session, week) != week:
            raise _refuse("verification_session_spans_blocks")
        if state == "outside":
            state = "undetermined"
        unknown_count += state == "undetermined"
        weeks.setdefault(week, set()).add(state)
    if discovery_weeks.intersection(weeks):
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
    determined = sum("undetermined" not in states for states in weeks.values())
    coverage = min(determined / completed, 1 - unknown_count / len(held_out_ids))
    if coverage < DEFAULT_TAU_COVERAGE or family is None or not family[0]:
        raise _refuse("admission_bound_unmet")
    lower = 1 - cp_upper(failed, completed, tail_probability=min(TAIL_PROBABILITY, 0.05 / family[0]))
    if lower < DEFAULT_TAU_CONFIDENCE:
        raise _refuse("admission_bound_unmet")
    return lower

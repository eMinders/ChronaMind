"""Blind U adapter. Every prediction uses public observations preceding its decision."""

import json
from collections.abc import Mapping
from datetime import timedelta
from itertools import pairwise
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from chronamind_cognition.facets import PublicEngine, infer_facet, propose_durable_facet
from chronamind_cognition.personalization import personalization_context, recommend_option
from custom_memory_engine.api.artifacts import ArtifactStats, VisibleReference
from custom_memory_engine.api.entry import CallerContext, EntryError
from custom_memory_engine.api.facet_predicate import Observation, read_observation
from custom_memory_engine.api.runtime import Receipt, Rejected
from evaluation.harness.models import Record
from evaluation.pilot.w5_gate_analysis import MODEL_FORM_BUDGETS, Noise
from evaluation.pilot.w5_public_personalization import Turn, ingest, probe

type UserAdapter = Literal["u-public-v1", "u-public-v2", "u-public-v3"]

Key = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class Event(Record):
    key: Key
    time: AwareDatetime
    text: str = Field(min_length=1, max_length=8192)

    def turn(self) -> Turn:
        return Turn(self.key, self.time, self.text)


class History(Record):
    """Public chronological windows for one option slot. Controls follow discovery."""

    discovery: tuple[Event, ...] = Field(min_length=1, max_length=128)
    held_out: tuple[Event, ...] = Field(min_length=1, max_length=128)
    controls: tuple[Event, ...] = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def chronological(self) -> Self:
        if any(
            a.time > b.time for group in (self.discovery, self.held_out, self.controls) for a, b in pairwise(group)
        ):
            raise ValueError("unordered_history_window")
        if self.discovery[-1].time >= min(self.held_out[0].time, self.controls[0].time):
            raise ValueError("overlapping_history_windows")
        return self


class Condition(Record):
    cluster: Key
    noise: Noise
    history: tuple[History, History]
    turns: tuple[Event, ...] = Field(min_length=40, max_length=40)

    @model_validator(mode="after")
    def timeline(self) -> Self:
        past = self.archive()
        keys = [t.key for t in (*past, *self.turns)]
        if (
            len(set(keys)) != len(keys)
            or past[-1].time >= self.turns[0].time
            or any(a.time >= b.time for a, b in pairwise(self.turns))
        ):
            raise ValueError("invalid_public_timeline")
        return self

    def archive(self) -> list[Event]:
        return sorted(
            (e for h in self.history for e in (*h.discovery, *h.held_out, *h.controls)), key=lambda e: e.time
        )


class PublicUsers(Record):
    version: Literal[1]
    suite: Literal["U"]
    edition: str
    conditions: tuple[Condition, ...]


async def _qualify_option(
    engine: PublicEngine,
    agent: CallerContext,
    index: int,
    history: History,
    ids: Mapping[str, str],
    method: Mapping[str, str],
) -> dict[str, object]:
    slot = f"context_{index}"
    discovery = [ids[event.key] for event in history.discovery]
    evidence: dict[str, object] = {"slot": slot, "discovery": discovery}
    target = await infer_facet(engine, agent, scope=agent.write_scope, slot=slot, source_ids=discovery, method=method)
    if target is None:
        return {**evidence, "operation": "infer", "outcome": "abstained"}
    if isinstance(target, Rejected) and target.reason_code in {
        "insufficient_evidence",
        "contradictory_derivation",
        "no_supporting_evidence",
        "protected_attribute_refused",
    }:
        return {**evidence, "operation": "infer", "outcome": "rejected", "detail": target.reason_code}
    if not isinstance(target, Receipt) or target.effect != "inferred":
        raise ValueError("unconfirmed_option_inference")
    # A regime change can leave only a suffix of discovery in the actual derivation.
    stats = await engine.call(agent, "stats", {"artifact_id": target.id})
    if (
        not isinstance(stats, ArtifactStats)
        or stats.artifact_id != target.id
        or not stats.support_ids
        or not set(stats.support_ids) <= set(discovery)
    ):
        raise ValueError("invalid_option_derivation")
    start = min(history.held_out[0].time, history.controls[0].time)
    end = max(history.held_out[-1].time, history.controls[-1].time) + timedelta(microseconds=1)
    verification = {
        "held_out_split_id": f"held-{index}",
        "negative_control_slice_id": f"outside-{index}",
        "support_context_key": "discovery",
        "held_out_context_key": "later",
        "outcome": "verified",
        "support_window": [history.discovery[0].time.isoformat(), start.isoformat()],
        "held_out_window": [start.isoformat(), end.isoformat()],
        "support_artifact_ids": stats.support_ids,
        "held_out_artifact_ids": [ids[e.key] for e in history.held_out],
        "negative_control_artifact_ids": [ids[e.key] for e in history.controls],
    }
    args = {"artifact_id": target.id, "verification": verification}
    evidence.update(operation="verify", **args)
    try:
        receipt = await engine.call(agent, "verify", args)
    except EntryError as exc:
        if exc.code == "precondition_failed" and exc.detail in {
            "admission_bound_unmet",
            "verification_block_null_unmet",
            "verification_majority_baseline_unmet",
        }:
            return {**evidence, "outcome": exc.code, "detail": exc.detail}
        raise
    if not isinstance(receipt, Receipt) or (receipt.id, receipt.effect) != (target.id, "verified"):
        raise ValueError("unconfirmed_option_verification")
    return {**evidence, "outcome": receipt.effect, "recorded_at": receipt.recorded_at.isoformat()}


async def run_condition_arm(
    engine: PublicEngine,
    user: CallerContext,
    agent: CallerContext,
    arm: str,
    case: Condition,
    methods: Mapping[str, Mapping[str, str]],
    queue: Path,
    *,
    adapter: UserAdapter = "u-public-v2",
) -> list[object]:
    """Return the scorer's decisions for steps 20 through 87, including actual correction outcomes."""
    model = arm in MODEL_FORM_BUDGETS
    ids = {}
    baseline: dict[str, tuple[str, str]] = {}

    def observe(event: Event) -> None:
        item = read_observation(event.key, user.write_scope, event.text)
        if item and item.value is not None:
            if arm == "X-static":
                baseline.setdefault(item.slot, (item.value, event.key))
            elif arm == "X-asserted-only" and event.text.startswith("I prefer the "):
                baseline[item.slot] = (item.value, event.key)

    for event in case.archive():
        ids[event.key] = await ingest(engine, user, event.turn())
        observe(event)
    if model:
        with queue.with_suffix(".options.jsonl").open("x", encoding="utf-8") as journal:
            for i, history in enumerate(case.history):
                outcome = await _qualify_option(engine, agent, i, history, ids, methods["option"])
                journal.write(json.dumps(outcome) + "\n")
                journal.flush()
    keys = {v: k for k, v in ids.items()}
    rows: list[object] = []
    snapshots = []
    sources: list[str] = []
    context2_history: list[tuple[str, str | None]] = []
    durable_history: list[Observation | None] = []
    latest = None
    expected_slot = None
    used = 0
    for i, event in enumerate(case.turns):
        step = i if i < 20 else 20 + 3 * (i - 20)
        prefs = {k: v for k, (v, _) in baseline.items()}
        if model:
            evidence = await personalization_context(engine, agent, scope=user.write_scope, use="form")
            for item in evidence:
                if item.semantic_slot and item.semantic_slot.startswith("preference."):
                    _, slot, value = item.semantic_slot.split(".")
                    if slot != "context_2" or (
                        item.artifact_id == latest and (expected_slot is None or item.semantic_slot == expected_slot)
                    ):
                        prefs.setdefault(slot, value)
        snapshots.append(
            {"time_point": step, "preferences": {k.replace("context_", "pref_"): v for k, v in prefs.items()}}
        )
        if i >= 20:
            slot = f"context_{i % 2}"
            form = prefs.get("context_2")
            if model and used >= MODEL_FORM_BUDGETS[arm]:
                form = None
            used += form is not None
            if model:
                rec = await recommend_option(engine, agent, scope=user.write_scope, slot=slot)
                offered = rec.option.value if rec else None
                items = await personalization_context(engine, agent, scope=user.write_scope, use="decision_support")
                precedents = sorted(
                    {
                        keys[r.source_id]
                        for item in items
                        if item.semantic_slot and item.semantic_slot.startswith(f"preference.{slot}.")
                        for r in item.provenance
                        if isinstance(r, VisibleReference) and r.source_id in keys
                    }
                )
            else:
                observed = baseline.get(slot)
                offered = observed[0] if observed else None
                precedents = [observed[1]] if observed else []
            rows.extend(
                (
                    {"action": form or "silver", "personalized": form is not None},
                    {"action": offered, "personalized": offered is not None},
                    {"precedents": precedents or None, "personalized": bool(precedents)},
                )
            )
        ingested_id = await ingest(engine, user, event.turn())
        sources.append(ingested_id)
        if model and adapter == "u-public-v2":
            parsed = read_observation(event.key, user.write_scope, event.text)
            context2_history.append((ingested_id, parsed.value if parsed and parsed.slot == "context_2" else None))
        if model and adapter == "u-public-v3":
            durable_history.append(read_observation(ingested_id, user.write_scope, event.text))
        observe(event)
        if model and 19 <= i < 39:
            support = sources[-5:]
            if adapter == "u-public-v2":
                # A contradiction or uninterpretable turn breaks the matching suffix.
                tail_value = context2_history[-1][1]
                support = []
                for source, value in reversed(context2_history[-5:]):
                    if value is None or value != tail_value:
                        break
                    support.append(source)
                support.reverse()
                if len(support) < 2:
                    latest = None
                    continue
            elif adapter == "u-public-v3":
                candidate = propose_durable_facet(durable_history, scope=user.write_scope, slot="context_2")
                if candidate is None:
                    latest = None
                    continue
                support = list(candidate.sources)
                expected_slot = candidate.predicate.key
            receipt = await infer_facet(
                engine,
                agent,
                scope=user.write_scope,
                slot="context_2",
                source_ids=support,
                method=methods["form"],
            )
            latest = receipt.id if isinstance(receipt, Receipt) else None
    correction = await probe(engine, user, agent, methods["probe"], sources[-5:], queue) if model else None
    if correction is not None:
        queue.with_suffix(".correction.json").write_text(
            json.dumps(
                {
                    "artifact_id": correction.artifact_id,
                    "predicate": correction.predicate,
                    "scope": correction.scope,
                    "active_constraint": correction.active_constraint,
                    "cycles": [
                        {"number": c.number, "outcome": c.outcome, "rederived_id": c.rederived_id}
                        for c in correction.cycles
                    ],
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
    rows.append({"snapshots": snapshots, "dissent_targeted": correction is not None, "lift_evidence": False})
    rows.extend([c.rederived_id is not None for c in correction.cycles] if correction else [False] * 7)
    return rows

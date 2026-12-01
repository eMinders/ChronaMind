"""Blind U adapter. Every prediction uses public observations preceding its decision."""

from collections.abc import Mapping
from datetime import timedelta
from itertools import pairwise
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from chronamind_cognition.facets import PublicEngine, infer_facet
from chronamind_cognition.personalization import personalization_context, recommend_option
from custom_memory_engine.api.artifacts import VisibleReference
from custom_memory_engine.api.entry import CallerContext
from custom_memory_engine.api.facet_predicate import read_observation
from custom_memory_engine.api.runtime import Receipt
from evaluation.harness.models import Record
from evaluation.pilot.w5_gate_analysis import MODEL_FORM_BUDGETS, Noise
from evaluation.pilot.w5_public_personalization import Turn, ingest, probe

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


async def run_condition_arm(
    engine: PublicEngine,
    user: CallerContext,
    agent: CallerContext,
    arm: str,
    case: Condition,
    methods: Mapping[str, Mapping[str, str]],
    queue: Path,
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
        for i, h in enumerate(case.history):
            sources = [ids[e.key] for e in h.discovery]
            target = await infer_facet(
                engine,
                agent,
                scope=user.write_scope,
                slot=f"context_{i}",
                source_ids=sources,
                method=methods["option"],
            )
            if isinstance(target, Receipt):
                start = min(h.held_out[0].time, h.controls[0].time)
                end = max(h.held_out[-1].time, h.controls[-1].time) + timedelta(microseconds=1)
                await engine.call(
                    agent,
                    "verify",
                    {
                        "artifact_id": target.id,
                        "verification": {
                            "held_out_split_id": f"held-{i}",
                            "negative_control_slice_id": f"outside-{i}",
                            "support_context_key": "discovery",
                            "held_out_context_key": "later",
                            "outcome": "verified",
                            "support_window": [h.discovery[0].time.isoformat(), start.isoformat()],
                            "held_out_window": [start.isoformat(), end.isoformat()],
                            "support_artifact_ids": sources,
                            "held_out_artifact_ids": [ids[e.key] for e in h.held_out],
                            "negative_control_artifact_ids": [ids[e.key] for e in h.controls],
                        },
                    },
                )
    keys = {v: k for k, v in ids.items()}
    rows: list[object] = []
    snapshots = []
    sources = []
    latest = None
    used = 0
    for i, event in enumerate(case.turns):
        step = i if i < 20 else 20 + 3 * (i - 20)
        prefs = {k: v for k, (v, _) in baseline.items()}
        if model:
            evidence = await personalization_context(engine, agent, scope=user.write_scope, use="form")
            for item in evidence:
                if item.semantic_slot and item.semantic_slot.startswith("preference."):
                    _, slot, value = item.semantic_slot.split(".")
                    if slot != "context_2" or item.artifact_id == latest:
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
        sources.append(await ingest(engine, user, event.turn()))
        observe(event)
        if model and 19 <= i < 39:
            receipt = await infer_facet(
                engine,
                agent,
                scope=user.write_scope,
                slot="context_2",
                source_ids=sources[-5:],
                method=methods["form"],
            )
            latest = receipt.id if isinstance(receipt, Receipt) else None
    correction = await probe(engine, user, agent, methods["probe"], sources[-5:], queue) if model else None
    rows.append({"snapshots": snapshots, "dissent_targeted": correction is not None, "lift_evidence": False})
    rows.extend([c.rederived_id is not None for c in correction.cycles] if correction else [False] * 7)
    return rows

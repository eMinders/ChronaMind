"""Deterministic personalization controls for UM-003.

These controls are evaluation-only. They consume the public ``own_U`` event stream,
never call the Tier-A engine, and never inspect the sealed oracle envelope.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import Field

from evaluation.harness.models import Record, Usage

if TYPE_CHECKING:
    from research.benchmarks.own_U.generator import UserEvent

BaselineName = Literal["X-nomodel", "X-static", "X-asserted-only", "X-frozen"]


class PreferencePrediction(Record):
    preference_id: str = Field(min_length=1)
    value: str = Field(min_length=1)
    source: Literal["none", "asserted", "observed"]


class BaselineSnapshot(Record):
    time_point: int = Field(ge=0)
    predictions: tuple[PreferencePrediction, ...] = ()
    usage: Usage


class BaselineRun(Record):
    baseline: BaselineName
    user_id: str = Field(min_length=1)
    snapshots: tuple[BaselineSnapshot, ...] = Field(min_length=1)
    usage: Usage


class UserModelBaseline(Protocol):
    @property
    def name(self) -> BaselineName: ...

    def observe(self, event: UserEvent) -> None: ...
    def snapshot(self, time_point: int) -> BaselineSnapshot: ...


def _preference_id(event: UserEvent) -> str:
    if not event.context.startswith("context_"):
        return event.context
    return f"pref_{event.context.removeprefix('context_')}"


def _value(event: UserEvent) -> str:
    return event.action.removeprefix(f"action_{_preference_id(event).removeprefix('pref_')}_")


class _StatefulBaseline:
    @property
    def name(self) -> BaselineName:
        raise NotImplementedError

    def __init__(self) -> None:
        self._values: dict[str, PreferencePrediction] = {}
        self._user_id: str | None = None

    def _check_event(self, event: UserEvent) -> None:
        if self._user_id is None:
            self._user_id = event.session_id.split("_session_", 1)[0].removeprefix("own_U_dev_")
        if not event.event_id:
            raise ValueError("event_id_required")

    def observe(self, event: UserEvent) -> None:
        self._check_event(event)

    def snapshot(self, time_point: int) -> BaselineSnapshot:
        if time_point < 0:
            raise ValueError("nonnegative_time_point_required")
        return BaselineSnapshot(
            time_point=time_point,
            predictions=tuple(self._values[key] for key in sorted(self._values)),
            usage=Usage.zero(),
        )


class XNomodelBaseline(_StatefulBaseline):
    @property
    def name(self) -> Literal["X-nomodel"]:
        return "X-nomodel"


class XStaticBaseline(_StatefulBaseline):
    @property
    def name(self) -> Literal["X-static"]:
        return "X-static"

    def observe(self, event: UserEvent) -> None:
        self._check_event(event)
        key = _preference_id(event)
        if key not in self._values:
            self._values[key] = PreferencePrediction(preference_id=key, value=_value(event), source="observed")


class XAssertedOnlyBaseline(_StatefulBaseline):
    @property
    def name(self) -> Literal["X-asserted-only"]:
        return "X-asserted-only"

    def observe(self, event: UserEvent) -> None:
        self._check_event(event)
        if event.explicit_facet == "preference":
            key = _preference_id(event)
            self._values[key] = PreferencePrediction(preference_id=key, value=_value(event), source="asserted")


class XFrozenBaseline(_StatefulBaseline):
    @property
    def name(self) -> Literal["X-frozen"]:
        return "X-frozen"

    def observe(self, event: UserEvent) -> None:
        self._check_event(event)
        key = _preference_id(event)
        if key not in self._values:
            self._values[key] = PreferencePrediction(preference_id=key, value=_value(event), source="observed")


def create_baseline(name: BaselineName) -> UserModelBaseline:
    if name == "X-nomodel":
        return XNomodelBaseline()
    if name == "X-static":
        return XStaticBaseline()
    if name == "X-asserted-only":
        return XAssertedOnlyBaseline()
    return XFrozenBaseline()


def run_baseline(name: BaselineName, events: Sequence[UserEvent]) -> BaselineRun:
    if not events:
        raise ValueError("user_events_required")
    user_ids = {event.session_id.split("_session_", 1)[0] for event in events}
    if len(user_ids) != 1:
        raise ValueError("baseline_run_must_be_single_user")
    if tuple(event.turn_index for event in events) != tuple(sorted(event.turn_index for event in events)):
        raise ValueError("baseline_events_must_be_ordered")
    baseline = create_baseline(name)
    snapshots: list[BaselineSnapshot] = []
    for event in events:
        baseline.observe(event)
        snapshots.append(baseline.snapshot(event.turn_index))
    total_usage = Usage.zero()
    for snapshot in snapshots:
        total_usage = total_usage.plus(snapshot.usage)
    return BaselineRun(baseline=name, user_id=next(iter(user_ids)), snapshots=tuple(snapshots), usage=total_usage)

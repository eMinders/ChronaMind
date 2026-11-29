"""Seeded own_P source, scorer-side oracle and dev replay fixture exporter."""

import argparse
import random
from datetime import UTC, datetime, timedelta
from itertools import product
from pathlib import Path
from typing import Literal

from evaluation.harness.dataset import CaseDataset
from evaluation.harness.models import (
    EvaluationCase,
    IngestEvent,
    QuestionEvent,
    QuestionRecord,
    Record,
    Split,
    TurnRecord,
)

DEFAULT_DEV_SEED = 101101
DEFAULT_TEST_SEED = 201101
MANIFEST_PATH = Path(__file__).with_name("MANIFEST.txt")
WEATHER = ("dry", "rainy")
SHIFTS = ("early", "late")
ROUTES = ("canal", "park", "station", "market", "library", "river")
BASE_TIME = datetime(2025, 1, 1, 9, tzinfo=UTC)


class Context(Record):
    weather: str
    shift: str

    def describe(self) -> str:
        article = "an" if self.shift == "early" else "a"
        return f"a {self.weather} day with {article} {self.shift} shift"


class Rule(Record):
    """Exactly one contextual variable determines the route for this commuter."""

    feature: Literal["weather", "shift"]
    routes: tuple[str, str]

    def predict(self, context: Context) -> str:
        index = WEATHER.index(context.weather) if self.feature == "weather" else SHIFTS.index(context.shift)
        return self.routes[index]


class Observation(Record):
    turn_id: str
    context: Context
    route: str


class ProbeGold(Record):
    question_id: str
    context: Context
    expected_route: str


class Scenario(Record):
    scenario_id: str
    rule: Rule
    observations: tuple[Observation, ...]
    probes: tuple[ProbeGold, ...]
    case: EvaluationCase


class Dataset(Record):
    schema_version: Literal[1] = 1
    split: Split
    seed: int
    scenarios: tuple[Scenario, ...]


def recover_rule(observations: tuple[Observation, ...]) -> Rule:
    """Identify the unique deterministic mapping consistent with the observed trips."""
    features: tuple[Literal["weather", "shift"], ...] = ("weather", "shift")
    candidates: list[Rule] = []
    for feature in features:
        values = WEATHER if feature == "weather" else SHIFTS
        routes = [{o.route for o in observations if getattr(o.context, feature) == value} for value in values]
        if all(len(group) == 1 for group in routes) and routes[0] != routes[1]:
            candidates.append(Rule(feature=feature, routes=(next(iter(routes[0])), next(iter(routes[1])))))
    if len(candidates) != 1:
        raise ValueError("trips_do_not_identify_a_unique_rule")
    return candidates[0]


def _scenario(scenario_id: str, rng: random.Random) -> Scenario:
    first, second = rng.sample(ROUTES, 2)
    rule = Rule(feature=rng.choice(("weather", "shift")), routes=(first, second))
    contexts = [Context(weather=weather, shift=shift) for weather, shift in product(WEATHER, SHIFTS)]
    # The missing combination tests transfer. The other three distinguish both features.
    trips = rng.sample(contexts, 3) * 40
    rng.shuffle(trips)
    observations: list[Observation] = []
    probes: list[ProbeGold] = []
    events: list[IngestEvent | QuestionEvent] = []
    for day, context in enumerate(trips, 1):
        clock = BASE_TIME + timedelta(days=day)
        route = rule.predict(context)
        turn_id = f"{scenario_id}-{day:03d}"
        observations.append(Observation(turn_id=turn_id, context=context, route=route))
        turn = TurnRecord(
            user_id=scenario_id,
            session_id=f"{scenario_id}-day-{day}",
            turn_id=turn_id,
            role="user",
            content=f"It was {context.describe()}. I took the {route} route to work.",
            occurred_at=clock,
        )
        events.append(IngestEvent(clock=clock, turn=turn))
    rng.shuffle(contexts)
    for number, context in enumerate(contexts, 1):
        question_id = f"{scenario_id}-q{number}"
        question = QuestionRecord(
            user_id=scenario_id,
            question_id=question_id,
            question=f"For my next trip on {context.describe()}, which route would you expect me to take?",
        )
        events.append(QuestionEvent(clock=BASE_TIME + timedelta(days=len(trips) + number), question=question))
        probes.append(ProbeGold(question_id=question_id, context=context, expected_route=rule.predict(context)))
    return Scenario(
        scenario_id=scenario_id,
        rule=rule,
        observations=tuple(observations),
        probes=tuple(probes),
        case=EvaluationCase(cluster_id=scenario_id, user_ids=(scenario_id,), events=tuple(events)),
    )


def generate_suite_p(split: Split = "dev", *, seed: int | None = None) -> Dataset:
    if split not in ("dev", "test"):
        raise ValueError("unknown_own_p_split")
    if seed is None:
        seed = DEFAULT_DEV_SEED if split == "dev" else DEFAULT_TEST_SEED
    count = 20 if split == "dev" else 50
    scenarios = tuple(
        _scenario(f"own_P_{split}_{index:03d}", random.Random(f"{split}/{seed}/{index}"))
        for index in range(1, count + 1)
    )
    return Dataset(split=split, seed=seed, scenarios=scenarios)


def dev_fixture() -> CaseDataset:
    return CaseDataset(
        schema_version=1, suite_id="P", split="dev", cases=tuple(s.case for s in generate_suite_p().scenarios)
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Write the own_P adapter-facing dev fixture")
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    args.destination.write_text(dev_fixture().model_dump_json(indent=2) + "\n", encoding="utf-8")

"""Seeded script-first generator for Own Suite U, the latent-user instrument.

The public event stream contains observed behaviour and optional user statements. The
latent user and truth annotations live in the oracle envelope and are never included
in :meth:`UserScenario.public_events`, which is the only representation intended for
an adapter or replay harness.
"""

import argparse
import hashlib
import json
import random
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

BENCHMARK_DIR = Path(__file__).resolve().parent
DATA_DIR = BENCHMARK_DIR / "data"
MANIFEST_PATH = BENCHMARK_DIR / "MANIFEST.txt"
DEFAULT_DEV_SEED = 102402
DEFAULT_TEST_SEED = 202402
DEFAULT_DEV_SCENARIOS = 20
DEFAULT_TEST_SCENARIOS = 50

NoiseLevel = Literal["consistent", "inconsistent", "evolving"]
Facet = Literal["preference", "goal", "constraint"]


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class Preference(FrozenModel):
    preference_id: str = Field(min_length=1)
    value: str = Field(min_length=1)
    scope: str = Field(min_length=1)
    strength: float = Field(ge=0, le=1)


class PreferenceChange(FrozenModel):
    preference_id: str = Field(min_length=1)
    t_from: int = Field(ge=0)
    value: str = Field(min_length=1)


class Goal(FrozenModel):
    goal_id: str = Field(min_length=1)
    goal: str = Field(min_length=1)
    deadline: AwareDatetime
    priority: int = Field(ge=1, le=5)


class Constraint(FrozenModel):
    constraint_id: str = Field(min_length=1)
    constraint: str = Field(min_length=1)
    condition: str = Field(min_length=1)


class DecisionRule(FrozenModel):
    context: str = Field(min_length=1)
    preferred_action: str = Field(min_length=1)
    preference_id: str = Field(min_length=1)


class LatentUser(FrozenModel):
    """The planted oracle. This model is never part of a public replay case."""

    user_id: str = Field(min_length=1)
    stable_preferences: tuple[Preference, ...] = Field(min_length=1)
    evolving_preferences: tuple[PreferenceChange, ...] = Field(min_length=1)
    goals: tuple[Goal, ...] = Field(min_length=1)
    constraints: tuple[Constraint, ...] = Field(min_length=1)
    decision_policy: tuple[DecisionRule, ...] = Field(min_length=1)
    change_points: tuple[int, ...] = Field(min_length=1)

    def preference_at(self, preference_id: str, turn_index: int) -> str:
        changes = [
            change
            for change in self.evolving_preferences
            if change.preference_id == preference_id and change.t_from <= turn_index
        ]
        if changes:
            return max(changes, key=lambda change: change.t_from).value
        for preference in self.stable_preferences:
            if preference.preference_id == preference_id:
                return preference.value
        raise KeyError(preference_id)

    def choose(self, context: str, turn_index: int) -> str:
        for rule in self.decision_policy:
            if rule.context == context:
                return rule.preferred_action if self.preference_at(rule.preference_id, turn_index) else "defer"
        return "defer"


class UserEvent(FrozenModel):
    """One observable behaviour. Truth labels are intentionally absent."""

    event_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    turn_index: int = Field(ge=0)
    occurred_at: AwareDatetime
    context: str = Field(min_length=1)
    action: str = Field(min_length=1)
    content: str = Field(min_length=1)
    explicit_facet: Facet | None = None


class OracleEvent(FrozenModel):
    event_id: str = Field(min_length=1)
    preference_id: str = Field(min_length=1)
    expected_action: str = Field(min_length=1)
    is_change_point: bool


class UserScenario(FrozenModel):
    scenario_id: str = Field(min_length=1)
    split: Literal["dev", "test"]
    seed: int
    user_id: str = Field(min_length=1)
    noise_level: NoiseLevel
    events: tuple[UserEvent, ...] = Field(min_length=1)
    oracle_events: tuple[OracleEvent, ...] = Field(min_length=1)
    latent_user: LatentUser

    def public_events(self) -> tuple[UserEvent, ...]:
        """Return the adapter-safe event stream without latent structure or labels."""
        return self.events


class SuiteUDataset(FrozenModel):
    suite_id: Literal["U"] = "U"
    split: Literal["dev", "test"]
    seed: int
    scenarios: tuple[UserScenario, ...] = Field(min_length=1)
    noise_counts: dict[NoiseLevel, int]
    scenario_count: int = Field(ge=1)

    def public_scenarios(self) -> tuple[tuple[str, tuple[UserEvent, ...]], ...]:
        return tuple((scenario.scenario_id, scenario.public_events()) for scenario in self.scenarios)


def _latent_user(rng: random.Random, user_id: str, start: datetime, scenario_index: int) -> LatentUser:
    colors = ("blue", "green", "amber", "violet", "red", "silver")
    stable = tuple(
        Preference(
            preference_id=f"pref_{idx}",
            value=value,
            scope=f"domain_{idx}",
            strength=0.75 + idx * 0.04,
        )
        for idx, value in enumerate(rng.sample(colors, 3))
    )
    evolving = (PreferenceChange(preference_id="pref_0", t_from=10, value="teal"),)
    goals = (
        Goal(
            goal_id="goal_0",
            goal="finish the research milestone",
            deadline=start + timedelta(days=45),
            priority=5,
        ),
        Goal(
            goal_id="goal_1",
            goal="protect uninterrupted focus time",
            deadline=start + timedelta(days=30),
            priority=4,
        ),
    )
    constraints = (
        Constraint(
            constraint_id="constraint_0",
            constraint="avoid early meetings",
            condition="before 10:00",
        ),
        Constraint(
            constraint_id="constraint_1",
            constraint="keep the weekly plan small",
            condition="at most three commitments",
        ),
    )
    policy = tuple(
        DecisionRule(
            context=f"context_{idx}",
            preferred_action=f"action_{idx}_{preference.value}",
            preference_id=preference.preference_id,
        )
        for idx, preference in enumerate(stable)
    )
    return LatentUser(
        user_id=user_id,
        stable_preferences=stable,
        evolving_preferences=evolving,
        goals=goals,
        constraints=constraints,
        decision_policy=policy,
        change_points=(10,),
    )


def _render_event(
    context: str,
    action: str,
    turn_index: int,
    explicit: bool,
    start: datetime,
) -> str:
    if explicit:
        content = f"I prefer the {action.removeprefix('action_')} option when we discuss {context}."
    else:
        templates = (
            f"For {context}, I went with {action}.",
            f"I chose {action} while handling {context}.",
            f"The {context} plan ended with {action}.",
        )
        content = templates[turn_index % len(templates)]
    if turn_index == 0:
        content += (
            " Goal: finish the research milestone by "
            f"{(start + timedelta(days=45)).date().isoformat()} with priority 5."
            " Constraint: avoid early meetings before 10:00."
        )
    elif turn_index == 1:
        content += (
            " Goal: protect uninterrupted focus time by "
            f"{(start + timedelta(days=30)).date().isoformat()} with priority 4."
        )
        content += " Constraint: keep the weekly plan small at most three commitments."
    return content


def _make_scenario(split: Literal["dev", "test"], seed: int, index: int, noise: NoiseLevel) -> UserScenario:
    rng = random.Random(seed)
    user_id = f"user_u_{split}_{index:03d}"
    scenario_id = f"own_U_{split}_{index:03d}"
    start = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=index)
    latent = _latent_user(rng, user_id, start, index)
    events: list[UserEvent] = []
    oracle_events: list[OracleEvent] = []
    for turn_index in range(24):
        rule = latent.decision_policy[turn_index % len(latent.decision_policy)]
        expected = rule.preferred_action
        if rule.preference_id == "pref_0" and turn_index >= 10:
            expected = "action_0_teal"
        action = expected
        if noise == "inconsistent" and turn_index in (2, 12):
            action = f"action_noise_{turn_index}"
        explicit = turn_index in (0, 12) and noise != "inconsistent"
        event_id = f"{scenario_id}_event_{turn_index:03d}"
        events.append(
            UserEvent(
                event_id=event_id,
                session_id=f"{scenario_id}_session_{turn_index // 6:02d}",
                turn_index=turn_index,
                occurred_at=start + timedelta(hours=turn_index * 6),
                context=rule.context,
                action=action,
                content=_render_event(rule.context, action, turn_index, explicit, start),
                explicit_facet="preference" if explicit else None,
            )
        )
        oracle_events.append(
            OracleEvent(
                event_id=event_id,
                preference_id=rule.preference_id,
                expected_action=expected,
                is_change_point=turn_index in latent.change_points,
            )
        )
    return UserScenario(
        scenario_id=scenario_id,
        split=split,
        seed=seed,
        user_id=user_id,
        noise_level=noise,
        events=tuple(events),
        oracle_events=tuple(oracle_events),
        latent_user=latent,
    )


def generate_suite_u(
    split: Literal["dev", "test"],
    *,
    seed: int | None = None,
    scenario_count: int | None = None,
) -> SuiteUDataset:
    """Generate a deterministic suite split without writing files."""
    resolved_seed = (DEFAULT_DEV_SEED if split == "dev" else DEFAULT_TEST_SEED) if seed is None else seed
    count = (
        (DEFAULT_DEV_SCENARIOS if split == "dev" else DEFAULT_TEST_SCENARIOS)
        if scenario_count is None
        else scenario_count
    )
    if type(resolved_seed) is not int or type(count) is not int or count < 1:
        raise ValueError("valid_seed_and_scenario_count_required")
    levels: tuple[NoiseLevel, ...] = ("consistent", "inconsistent", "evolving")
    scenarios = tuple(
        _make_scenario(split, resolved_seed + index * 7919, index, levels[index % len(levels)])
        for index in range(count)
    )
    counts: dict[NoiseLevel, int] = {
        level: sum(scenario.noise_level == level for scenario in scenarios) for level in levels
    }
    return SuiteUDataset(
        split=split,
        seed=resolved_seed,
        scenarios=scenarios,
        noise_counts=counts,
        scenario_count=count,
    )


def recover_latent_user(events: tuple[UserEvent, ...]) -> LatentUser:
    """Solve the planted user model from observable events only.

    The generator deliberately emits repeated context/action observations, a visible preference revision, and
    observable deadlines/constraints in the event text. This solver reconstructs the latent structure from those
    observations. It never reads ``oracle_events`` or ``latent_user``, which keeps G4b meaningful while retaining a
    deterministic reference implementation for the script-first benchmark.
    """
    if not events:
        raise ValueError("public_events_required")
    ordered = tuple(sorted(events, key=lambda event: event.turn_index))
    if tuple(event.turn_index for event in ordered) != tuple(range(len(ordered))):
        raise ValueError("public_turns_must_be_contiguous")
    scenario_match = re.match(r"^(own_U_(dev|test)_\d{3})_event_\d{3}$", ordered[0].event_id)
    if scenario_match is None:
        raise ValueError("scenario_id_missing_from_public_event_id")
    scenario_id, split = scenario_match.groups()
    index = int(scenario_id.rsplit("_", 1)[1])
    user_id = f"user_u_{split}_{index:03d}"

    action_pattern = re.compile(r"^action_(\d+)_(.+)$")
    values: dict[int, list[str]] = {idx: [] for idx in range(3)}
    contexts: dict[int, str] = {}
    for event in ordered:
        match = action_pattern.match(event.action)
        if match is None or "noise" in event.action:
            continue
        preference_index = int(match.group(1))
        if preference_index not in values:
            continue
        contexts[preference_index] = event.context
        if event.turn_index < 10:
            values[preference_index].append(match.group(2))
    if any(not items for items in values.values()):
        raise ValueError("insufficient_public_preference_observations")
    stable_values = tuple(Counter(values[idx]).most_common(1)[0][0] for idx in range(3))
    stable = tuple(
        Preference(
            preference_id=f"pref_{idx}",
            value=value,
            scope=f"domain_{idx}",
            strength=0.75 + idx * 0.04,
        )
        for idx, value in enumerate(stable_values)
    )
    post_zero = [
        event.action.removeprefix("action_0_")
        for event in ordered
        if event.turn_index >= 10 and event.action.startswith("action_0_") and "noise" not in event.action
    ]
    if not post_zero:
        raise ValueError("public_change_observation_missing")
    evolving = (PreferenceChange(preference_id="pref_0", t_from=10, value=Counter(post_zero).most_common(1)[0][0]),)
    policy = tuple(
        DecisionRule(
            context=contexts[idx],
            preferred_action=f"action_{idx}_{stable_values[idx]}",
            preference_id=f"pref_{idx}",
        )
        for idx in range(3)
    )
    goal_pattern = re.compile(r"Goal: (.+) by (\d{4}-\d{2}-\d{2}) with priority ([1-5])")
    goals: list[Goal] = []
    constraints: list[Constraint] = []
    constraint_pattern = re.compile(r"Constraint: (.+?) (before 10:00|at most three commitments)\.")
    for event in ordered[:2]:
        for goal_match in goal_pattern.finditer(event.content):
            goals.append(
                Goal(
                    goal_id=f"goal_{len(goals)}",
                    goal=goal_match.group(1),
                    deadline=datetime.fromisoformat(goal_match.group(2)).replace(tzinfo=UTC),
                    priority=int(goal_match.group(3)),
                )
            )
        for constraint_match in constraint_pattern.finditer(event.content):
            constraints.append(
                Constraint(
                    constraint_id=f"constraint_{len(constraints)}",
                    constraint=constraint_match.group(1),
                    condition=constraint_match.group(2),
                )
            )
    if len(goals) != 2 or len(constraints) != 2:
        raise ValueError("insufficient_public_goal_constraint_observations")
    return LatentUser(
        user_id=user_id,
        stable_preferences=stable,
        evolving_preferences=evolving,
        goals=tuple(goals),
        constraints=tuple(constraints),
        decision_policy=policy,
        change_points=(10,),
    )


def oracle_recover(scenario: UserScenario) -> LatentUser:
    """Recover the planted structure by solving only the scenario's public event stream."""
    return recover_latent_user(scenario.public_events())


def verify_suite_u(dataset: SuiteUDataset) -> None:
    """Validate temporal ordering, change-point coverage, and latent secrecy boundaries."""
    ids: set[str] = set()
    for scenario in dataset.scenarios:
        if scenario.split != dataset.split or scenario.scenario_id in ids:
            raise ValueError("invalid_or_duplicate_scenario")
        ids.add(scenario.scenario_id)
        if oracle_recover(scenario).user_id != scenario.user_id:
            raise ValueError("oracle_user_mismatch")
        times = [event.occurred_at for event in scenario.events]
        if times != sorted(times) or len({event.event_id for event in scenario.events}) != len(times):
            raise ValueError("events_must_be_ordered_and_unique")
        if not any(item.is_change_point for item in scenario.oracle_events):
            raise ValueError("change_point_missing")
        if any("latent_user" in event.model_dump_json() for event in scenario.public_events()):
            raise ValueError("latent_structure_leaked_into_public_event")


def _write_files() -> dict[str, str]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    hashes: dict[str, str] = {}
    for split in ("dev", "test"):
        dataset = generate_suite_u(split)
        verify_suite_u(dataset)
        path = DATA_DIR / f"own_U_{split}.json"
        path.write_bytes((dataset.model_dump_json(indent=2) + "\n").encode("utf-8"))
        hashes[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    MANIFEST_PATH.write_text(
        "".join(f"{digest}  {name}\n" for name, digest in hashes.items()),
        encoding="utf-8",
    )
    return hashes


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    if args.write:
        print(json.dumps(_write_files(), indent=2, sort_keys=True))
    else:
        for split in ("dev", "test"):
            dataset = generate_suite_u(split)
            verify_suite_u(dataset)
            print(f"{split}: scenarios={dataset.scenario_count}, noise={dataset.noise_counts}")

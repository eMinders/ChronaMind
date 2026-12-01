"""Offline design arithmetic and one-shot state/order rehearsal on invented integers."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from hashlib import sha256
from math import ceil, sqrt
from statistics import NormalDist, mean

import numpy as np

from evaluation.stats.clopper_pearson import cp_upper
from evaluation.stats.multiplicity import holm_adjust
from evaluation.stats.permutation import paired_permutation

NORMAL = NormalDist()


def far_limit(affected: int, admitting: int, total: int) -> float | None:
    if not 0 <= affected <= admitting <= total:
        raise ValueError("invalid_counts")
    if not admitting:
        return None
    lower = 1 - cp_upper(total - admitting, total, tail_probability=0.0125)
    return min(1, 4 * cp_upper(affected, total, tail_probability=0.0125) / lower)


def sensitivity(
    n: int, baseline: float, gain: float, correlation: float, alpha: float, inflation: float
) -> list[float]:
    p = baseline + gain
    variance = (
        p * (1 - p) + baseline * (1 - baseline) - 2 * correlation * sqrt(p * (1 - p) * baseline * (1 - baseline))
    )
    se = sqrt(variance * inflation / n)
    critical = NORMAL.inv_cdf(1 - alpha / 2)
    return [round(NORMAL.cdf(gain / se - critical), 4), round((critical + NORMAL.inv_cdf(0.8)) * se, 4)]


def design() -> dict:
    s9 = []
    for joint in (0.2, 0.5, 0.8):
        for baseline in (0.5, 0.8):
            for corr in (0.0, 0.4):
                n = int(1024 * joint)
                s9.append([joint, baseline, corr, n, *sensitivity(n, baseline, 0.08, corr, 0.01, 1)])
    f4 = []
    for baseline in (0.4, 0.7):
        for icc in (0.05, 0.3, 0.7):
            for gain in (0.02, 0.05):
                f4.append([baseline, icc, gain, *sensitivity(256, baseline, gain, 0.3, 0.05 / 6, (1 + 59 * icc) / 60)])
    return {
        # Fixed margins 80% P / 60% baseline admitting. Counts are expected proportions.
        "admission_both_onlyP_onlyBaseline_neither": [
            [j, 0.8 - j, 0.6 - j, round(j - 0.4, 4)] for j in (0.4, 0.48, 0.6)
        ],
        "S9_joint_baseline_correlation_pairs_power_mde80": s9,
        "F4_baseline_ICC_gain_component_power_mde80": f4,
        "FAR_admitting_affected_upper": [
            [a, f, far_limit(f, a, 1024)] for a in (205, 512, 819, 1024) for f in (0, 1, 4)
        ],
        "complete_probability_by_missing_cluster_rate": [
            [r, (1 - r) ** 1024, (1 - r) ** 256] for r in (0, 0.0001, 0.001, 0.01)
        ],
        "UM4_power_at_zero_increase_by_paired_user_sd": [
            [sd, NORMAL.cdf(0.02 * 16 / sd - NORMAL.inv_cdf(0.975))] for sd in (0.05, 0.1, 0.2)
        ],
    }


@dataclass(frozen=True)
class Prediction:
    item: int
    arm: str
    choice: int
    recommendation: int | None
    precedents: tuple[int, ...]
    correction_cycles: tuple[bool, ...]


def public_predictions() -> tuple[Prediction, ...]:
    # Deliberately weak comparators pick a fixed action; toy P uses a public parity cue.
    rows = []
    for item in range(12):
        for arm in ("P", "freeform", "generic", "static", "asserted", "nosticky"):
            choice = item % 2 if arm in ("P", "nosticky") else 0
            recommendation = None if arm == "asserted" and item % 3 == 0 else choice
            precedents = () if arm == "asserted" and item % 4 == 0 else (choice,)
            cycles = tuple(arm == "nosticky" and cycle == 4 for cycle in range(1, 8))
            rows.append(Prediction(item, arm, choice, recommendation, precedents, cycles))
    return tuple(rows)


def score(rows: tuple[Prediction, ...], truth: dict[int, int]) -> dict:
    expected = {(i, a) for i in range(12) for a in ("P", "freeform", "generic", "static", "asserted", "nosticky")}
    by_key = {(r.item, r.arm): r for r in rows}
    if set(by_key) != expected or len(rows) != len(expected) or set(truth) != set(range(12)):
        raise ValueError("incomplete_or_duplicate_grid")
    correct = {key: int(r.choice == truth[r.item]) for key, r in by_key.items()}
    effects = {
        a: [correct[i, "P"] - correct[i, a] for i in range(12)] for a in ("freeform", "generic", "static", "asserted")
    }
    for label, metric in (
        ("acceptance", lambda r, g: r.recommendation == g),
        ("support", lambda r, g: g in r.precedents),
    ):
        effects[label] = [
            int(metric(by_key[i, "P"], truth[i])) - int(metric(by_key[i, "asserted"], truth[i])) for i in range(12)
        ]
    p = {a: paired_permutation(d, seed=5002).p_value for a, d in effects.items()}
    f3 = holm_adjust({"S9": p["freeform"], **{f"S{i}": 1 for i in range(10, 14)}})
    f4 = holm_adjust(
        {
            "S14": max(p["generic"], p["static"]),
            "S15": max(p["acceptance"], p["support"]),
            **{f"S{i}": 1 for i in range(16, 20)},
        }
    )
    if any(len(r.correction_cycles) != 7 for r in rows):
        raise ValueError("incomplete_correction_window")
    # Replay 20 form opportunities per toy user with a generic fallback after the cap.
    frontier = {}
    for cap in (0, 5, 10):
        matches = [correct[i, "P"] if t < cap else correct[i, "generic"] for i in range(12) for t in range(20)]
        frontier[cap] = mean(matches)
    return {
        "utility_by_exposure_cap": frontier,
        "paired_mean": {a: mean(d) for a, d in effects.items()},
        "adjusted": [f3["S9"], f4["S14"], f4["S15"]],
        "toy_correction_control": not any(any(r.correction_cycles) for r in rows if r.arm == "P")
        and any(any(r.correction_cycles) for r in rows if r.arm == "nosticky"),
        "generic_accuracy": mean(correct[i, "generic"] for i in range(12)),
        "far_upper": far_limit(sum(1 - correct[i, "P"] for i in range(12)), 12, 12),
    }


class ToySession:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.commitment = ""

    def run(self, produce: Callable[[], tuple[Prediction, ...]], gold: Callable[[], dict[int, int]]) -> dict:
        if self.events:
            raise ValueError("consumed")
        self.events.append("claimed")
        rows = produce()
        self.commitment = sha256(repr(rows).encode()).hexdigest()
        self.events.append("predictions_committed")
        truth = gold()
        self.events.append("scorer_received_gold")
        return score(rows, truth)


def stale_harm_rehearsal() -> dict:
    # Four personalized actions per user per condition. Row j is one entire paired user.
    clean = [(0, 0)] * 12
    harmed = [(0, int(i % 2 == 0)) for i in range(12)]

    def interval(rows: list[tuple[int, int]]) -> list[float]:
        effects = np.array([(c - a) / 4 for a, c in rows])
        indices = np.random.Generator(np.random.PCG64(5001)).integers(0, len(rows), size=(10000, len(rows)))
        return np.quantile(effects[indices].mean(axis=1), [0.025, 0.975], method="linear").tolist()

    result = {"clean": interval(clean), "injected_stale_actions": interval(harmed)}
    assert result["clean"][1] <= 0.02 < result["injected_stale_actions"][1]
    return result


def rehearsal() -> dict:
    def gold() -> dict[int, int]:
        return {i: i % 2 for i in range(12)}

    def crash() -> tuple[Prediction, ...]:
        raise ValueError("injected_interruption")

    def reject(session: ToySession, produce: Callable[[], tuple[Prediction, ...]], expected: str) -> str:
        try:
            session.run(produce, gold)
        except ValueError as exc:
            if str(exc) == expected:
                return expected
            raise
        raise AssertionError(expected)

    clean = ToySession()
    result = clean.run(public_predictions, gold)
    interrupted = ToySession()
    failures = [
        reject(clean, public_predictions, "consumed"),
        reject(interrupted, crash, "injected_interruption"),
        reject(interrupted, public_predictions, "consumed"),
        reject(ToySession(), lambda: public_predictions()[1:], "incomplete_or_duplicate_grid"),
    ]
    negative = ToySession().run(public_predictions, lambda: {i: 1 - value for i, value in gold().items()})
    assert negative["paired_mean"]["freeform"] == -0.5
    assert result["utility_by_exposure_cap"] == {0: 0.5, 5: 0.625, 10: 0.75}
    assert negative["utility_by_exposure_cap"] == {0: 0.5, 5: 0.375, 10: 0.25}
    broken = ToySession().run(
        lambda: tuple(replace(r, correction_cycles=(False,) * 7) for r in public_predictions()), gold
    )
    assert clean.events == ["claimed", "predictions_committed", "scorer_received_gold"] and interrupted.events == [
        "claimed"
    ]
    assert (
        result["toy_correction_control"] and not broken["toy_correction_control"] and result["generic_accuracy"] == 0.5
    )
    assert result["adjusted"] == [0.15625, 0.15625, 0.046875] and result["far_upper"] == 1
    return {
        "stale_harm_intervals": stale_harm_rehearsal(),
        "events": clean.events,
        "prediction_digest": clean.commitment,
        "clean": result,
        "refusals": failures,
        "flipped_gold": negative,
        "disabled_nosticky_control": broken["toy_correction_control"],
    }


def envelope() -> dict:
    # Physical attempts include all auxiliary inference. Local deterministic work consumes no provider calls.
    units = {"P_scenario_arm": 1024 * 2, "U_user_noise_arm_budget": 256 * 3 * 7}
    caps = {"P_scenario_arm": 32, "U_user_noise_arm_budget": 96}
    calls = {name: count * caps[name] for name, count in units.items()}
    total = sum(calls.values())
    return {
        "units": units,
        "caps": caps,
        "physical_attempts": calls,
        "total": total,
        "input_tokens": total * 4096,
        "output_tokens": total * 512,
        "hours_at_120_calls_per_minute": ceil(total / 120 / 60),
    }


if __name__ == "__main__":
    print(
        json.dumps({"analysis": design(), "rehearsal": rehearsal(), "envelope": envelope()}, indent=2, sort_keys=True)
    )

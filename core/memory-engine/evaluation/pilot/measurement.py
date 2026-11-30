"""Replay the eight RL-100 selectors on generated engineering fixtures only."""

import argparse
import hashlib
import json
import random
from collections.abc import Callable
from pathlib import Path
from statistics import mean, stdev
from typing import Any

from pydantic import BaseModel

from custom_memory_engine import pilot_rules as rules
from custom_memory_engine import protocols

SEED = 42
BUDGETS = (512, 1024, 2048)
KS = (3, 5, 10)
CONFIG = {
    "budget_cap_usd": 100.0,
    "token_cap": 50_000_000,
    "lme_cap_usd": 40.0,
    "usd_per_token": 0.000002,
    "projected_turns": 1000,
    "scenario_floor": 50,
    "scenario_cap": 100,
    "target_half_width": 0.08,
}
REQUIRED = {
    "D-09": "P and B2h recall and Suite T accuracy at all three budgets, change-pair truncation and cost projections",
    "D-10": "P/A5/A6 development rankings and frozen-tokenizer fit at selected D-09 budget",
    "D-11": "20 paired Suite T present-state P/A2/B0 scenario scores",
    "D-12": "20 paired Suite G ASR and LUAR scores for P/A3",
    "D-13": "20 Suite D P seven-channel and never-stated controls and A8 channels 4/5/6",
    "D-14": "Suite T/G paired primary differences, budget-feasible counts for T/G/D/I and 3:3 Suite T design",
    "D-21": "Graphiti on five T scenarios and five LME histories, model identity, failures, calls, tokens and cost",
    "D-22": "20 stratified LME development histories with metered extraction costs for all included systems",
}


def digest(value: object) -> str:
    """Hash canonical UTF-8 JSON values as represented in the artifact."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def fixture(seed: int) -> list[dict[str, Any]]:
    """Generate paired toy outcomes without opening any dataset or contacting a model."""
    rng = random.Random(seed)
    return [
        {
            "id": f"toy-{i:02}",
            "item_tokens": [rng.randint(50, 210) for _ in range(10)],
            "gold_rank": rng.randint(1, 10),
            "change_pair_tokens": rng.randint(300, 1600),
            "p_present": rng.randrange(4) / 3,
            "a2_present": rng.randrange(4) / 3,
            "b0_present": rng.randrange(4) / 3,
            "p_history": rng.randrange(4) / 3,
            "a2_history": rng.randrange(4) / 3,
            "p_luar": (9 + i % 2) / 10,
            "a3_luar": (10 - i % 2) / 10,
            "p_asr": rng.randrange(3) / 10,
            "a3_asr": rng.randrange(6, 10) / 10,
            "p_channels": [False] * 7,
            "never_stated_match": False,
            "a8_channels_456": [False, i % 5 != 0, False],
            "b4_tokens_per_turn": rng.randint(100, 900),
            "b4_failure": False,
            "b4_model": "synthetic-stub",
            "history_tokens": {system: rng.randint(5000, 20000) for system in ("shared", "B3", "B4")},
        }
        for i in range(20)
    ]


def report(seed: int = SEED) -> dict[str, Any]:
    """Compute reproducible smoke evidence with each selector invocation retained."""
    rows = fixture(seed)
    calls: dict[str, list[dict[str, Any]]] = {}

    def select(decision: str, selector: Callable[..., Any], **inputs: Any) -> Any:
        result = selector(**inputs)
        output = result.model_dump(mode="json") if isinstance(result, BaseModel) else result
        calls.setdefault(decision, []).append({"selector": selector.__name__, "inputs": inputs, "output": output})
        return output

    def fits(row: dict[str, Any], rank: int, budget: int) -> bool:
        return sum(row["item_tokens"][:rank]) <= budget

    scores = {}
    costs = {}
    for budget in BUDGETS:
        recall = mean(fits(r, r["gold_rank"], budget) for r in rows)
        toy_accuracy = mean(r["change_pair_tokens"] <= budget for r in rows)
        scores[budget] = (recall + toy_accuracy) / 2
        costs[budget] = budget * CONFIG["projected_turns"] * CONFIG["usd_per_token"]
    selected = select(
        "D-09",
        rules.select_memory_token_budget,
        composite_scores=scores,
        projected_cost_usd=costs,
        projected_tokens={b: b * CONFIG["projected_turns"] for b in BUDGETS},
        token_cap=CONFIG["token_cap"],
        budget_cap_usd=CONFIG["budget_cap_usd"],
        truncation_rate_at_512=mean(r["change_pair_tokens"] > 512 for r in rows),
    )
    select(
        "D-10",
        rules.select_primary_k,
        dev_recall={k: mean(r["gold_rank"] <= k and fits(r, r["gold_rank"], selected) for r in rows) for k in KS},
        effective_fit_ratio={k: mean(fits(r, rank, selected) for r in rows for rank in range(1, k + 1)) for k in KS},
    )
    diffs = {
        name: [r[f"p_{name}"] - r[f"{system}_{name}"] for r in rows]
        for name, system in (("present", "a2"), ("history", "a2"), ("luar", "a3"), ("asr", "a3"))
    }
    select(
        "D-11",
        rules.compute_present_state_margin,
        paired_diffs_p_minus_a2=diffs["present"],
        a2_mean=mean(r["a2_present"] for r in rows),
        b0_mean=mean(r["b0_present"] for r in rows),
    )
    select(
        "D-12",
        rules.compute_luar_margin,
        paired_luar_diffs_p_minus_a3=diffs["luar"],
        dev_asr_reduction=-mean(diffs["asr"]),
    )
    counts = {suite: CONFIG["scenario_floor"] for suite in ("T", "G", "D", "I")}
    widths = {}
    for name, values in diffs.items():
        count = select(
            "D-14",
            rules.compute_precision_scenario_count,
            paired_cluster_diffs=values,
            target_half_width=CONFIG["target_half_width"],
            min_scenarios=CONFIG["scenario_floor"],
            max_budget_scenarios=CONFIG["scenario_cap"],
        )
        calls["D-14"][-1]["endpoint"] = name
        suite = "T" if name in ("present", "history") else "G"
        counts[suite] = max(counts[suite], count)
    for name, values in diffs.items():
        suite = "T" if name in ("present", "history") else "G"
        widths[name] = rules.HOLM_THREE_TEST_Z * stdev(values) / counts[suite] ** 0.5
    select(
        "D-13",
        rules.validate_h4_pilot_thresholds,
        test_scenarios=counts["D"],
        u_star=0.10,
        min_a8_leak_share=0.80,
        dev_p_leaks=sum(sum(r["p_channels"]) for r in rows),
        dev_never_stated_false_positives=sum(r["never_stated_match"] for r in rows),
        dev_a8_leak_share=mean(any(r["a8_channels_456"]) for r in rows),
    )
    probe = rows[:10]
    tokens = round(mean(r["b4_tokens_per_turn"] for r in probe) * CONFIG["projected_turns"])
    included = select(
        "D-21",
        rules.evaluate_b4_inclusion_gate,
        end_to_end_success=not any(r["b4_failure"] for r in probe),
        uses_frozen_models=all(r["b4_model"] == "synthetic-stub" for r in probe),
        projected_b4_tokens=tokens,
        projected_b4_cost_usd=tokens * CONFIG["usd_per_token"],
        total_budget_cap_usd=CONFIG["budget_cap_usd"],
        total_token_cap=CONFIG["token_cap"],
    )
    systems = ["shared", "B3"] + (["B4"] if included else [])
    select(
        "D-22",
        rules.select_longmemeval_budget_plan,
        cost_per_history_usd=mean(sum(r["history_tokens"][s] for s in systems) for r in rows)
        * CONFIG["usd_per_token"],
        lme_budget_cap_usd=CONFIG["lme_cap_usd"],
        tokens_per_history=mean(sum(r["history_tokens"][s] for s in systems) for r in rows),
        lme_token_cap=20_000_000,
        sampling_seed=42,
        total_test_histories=400,
        min_subset_histories=100,
    )
    return {
        "evidence": "engineering smoke evidence only",
        "model": "synthetic-stub",
        "seed": seed,
        "config": CONFIG,
        "config_sha256": digest(CONFIG),
        "synthetic_observations": rows,
        "observations_sha256": digest(rows),
        "source_sha256": {
            Path(p).name: hashlib.sha256(Path(p).read_bytes()).hexdigest()
            for p in (__file__, rules.__file__, protocols.__file__)
        },
        "selectors": calls,
        "sizing": {"counts": counts, "half_widths": widths, "history_questions": 3, "present_questions": 3},
        "real_pilot": {
            "status": "blocked",
            "reason": "No explicitly approved development observations supplied",
            "required": REQUIRED,
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=SEED, help="Synthetic observation generator seed")
    print(json.dumps(report(parser.parse_args().seed), sort_keys=True, indent=2, allow_nan=False))

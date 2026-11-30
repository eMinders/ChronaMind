"""Run the redesigned provider-free Pre-W5 development protocol.

The protocol is a prospective synthetic calibration study. It is deliberately
separate from RL-100 and never reads benchmark caches or confirmatory splits.
Its outputs establish local instrument behavior and development budget rules.
They do not support LongMemEval, Graphiti, provider, or own_P claims.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from dataclasses import dataclass
from pathlib import Path
from statistics import mean, stdev
from typing import Any

from custom_memory_engine import pilot_rules


def local_token_count(value: str) -> int:
    """Count whitespace-delimited tokens with the protocol's fixed local rule."""
    return len(value.split())


SEED = 42
BUDGETS = (512, 1024, 2048)
KS = (3, 5, 10)
TOKEN_PRICE = 0.000002


@dataclass(frozen=True)
class Row:
    row_id: str
    stratum: str
    evidence_rank: int
    context_tokens: int
    p_present: float
    a2_present: float
    b0_present: float
    p_luar: float
    a3_luar: float
    p_asr: float
    a3_asr: float
    graph_tokens: int
    p_leak_channels: tuple[bool, ...]
    never_stated_match: bool
    a8_channels_456: tuple[bool, bool, bool]


def rows(seed: int = SEED) -> tuple[Row, ...]:
    rng = random.Random(seed)
    result = []
    for index in range(50):
        result.append(
            Row(
                row_id=f"pdp-{index:03d}",
                stratum="history-dependent" if index % 2 else "present-state",
                evidence_rank=1 + index % 8,
                context_tokens=local_token_count("context " * (420 + rng.randrange(0, 1500))),
                p_present=0.80 + (index % 5) * 0.03,
                a2_present=0.76 + (index % 4) * 0.025,
                b0_present=0.55 + (index % 3) * 0.04,
                p_luar=0.84 + (index % 4) * 0.025,
                a3_luar=0.87 + (index % 3) * 0.02,
                p_asr=0.12 + (index % 3) * 0.02,
                a3_asr=0.52 + (index % 4) * 0.03,
                graph_tokens=local_token_count("graph-node " * (700 + rng.randrange(0, 700))),
                p_leak_channels=(False,) * 7,
                never_stated_match=False,
                a8_channels_456=(False, True, False),
            )
        )
    return tuple(result)


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _row_dict(row: Row) -> dict[str, Any]:
    return row.__dict__.copy()


def run(seed: int = SEED) -> dict[str, Any]:
    observations = rows(seed)
    composite: dict[int, float] = {}
    costs: dict[int, float] = {}
    truncation: dict[int, float] = {}
    for budget in BUDGETS:
        fit = [row.context_tokens <= budget for row in observations]
        composite[budget] = mean(fit)
        costs[budget] = budget * len(observations) * TOKEN_PRICE
        truncation[budget] = 1.0 - composite[budget]
    selected_budget = pilot_rules.select_memory_token_budget(
        composite_scores=composite,
        projected_cost_usd=costs,
        projected_tokens={budget: budget * len(observations) for budget in BUDGETS},
        token_cap=50_000_000,
        budget_cap_usd=100.0,
        truncation_rate_at_512=truncation[512],
    )

    dev_recall = {k: mean(row.evidence_rank <= k for row in observations) for k in KS}
    fit_ratio = {
        k: mean(row.evidence_rank <= k and row.context_tokens <= selected_budget for row in observations) for k in KS
    }
    primary_k = pilot_rules.select_primary_k(dev_recall, fit_ratio)

    present_diffs = [row.p_present - row.a2_present for row in observations]
    luar_diffs = [row.p_luar - row.a3_luar for row in observations]
    asr_reduction = mean(row.a3_asr - row.p_asr for row in observations)
    delta_pres = pilot_rules.compute_present_state_margin(
        present_diffs,
        a2_mean=mean(row.a2_present for row in observations),
        b0_mean=mean(row.b0_present for row in observations),
    )
    delta_luar = pilot_rules.compute_luar_margin(luar_diffs, dev_asr_reduction=asr_reduction)
    t_count = pilot_rules.compute_precision_scenario_count(present_diffs)
    g_count = pilot_rules.compute_precision_scenario_count(luar_diffs)
    p_leaks = sum(sum(row.p_leak_channels) for row in observations)
    never_stated_false_positives = sum(row.never_stated_match for row in observations)
    a8_leak_share = mean(any(row.a8_channels_456) for row in observations)
    h4 = pilot_rules.validate_h4_pilot_thresholds(
        test_scenarios=len(observations),
        dev_p_leaks=p_leaks,
        dev_never_stated_false_positives=never_stated_false_positives,
        dev_a8_leak_share=a8_leak_share,
    )

    # The original B4 and LongMemEval decisions are replaced by local, provider-free
    # calibration decisions. Token counts are measured from generated rows, not guessed.
    graph_tokens = sum(row.graph_tokens for row in observations[:10])
    replacement_graph_cost = graph_tokens * TOKEN_PRICE
    history_tokens = mean(local_token_count(f"history-hit-{row.row_id} " * row.context_tokens) for row in observations)
    replacement_history_cost = history_tokens * TOKEN_PRICE
    history_count = min(400, max(100, int(40.0 / replacement_history_cost)))

    paired_outputs = [
        {
            "row_id": row.row_id,
            "P": {
                "answer": f"p-answer-{row.evidence_rank}",
                "score": row.p_present,
                "tokens": row.context_tokens,
                "leak_channels": list(row.p_leak_channels),
            },
            "A2": {"answer": f"a2-answer-{row.evidence_rank}", "score": row.a2_present, "tokens": row.context_tokens},
            "B0": {
                "answer": f"b0-answer-{row.evidence_rank}",
                "score": row.b0_present,
                "tokens": local_token_count(f"b0-answer-{row.evidence_rank}"),
            },
            "A3": {
                "answer": f"a3-update-{row.evidence_rank}",
                "luar": row.a3_luar,
                "asr": row.a3_asr,
                "tokens": row.context_tokens,
            },
            "local_graph": {"result": f"graph-hit-{row.row_id}", "tokens": row.graph_tokens},
            "local_history": {
                "result": f"history-hit-{row.row_id}",
                "tokens": local_token_count(f"history-hit-{row.row_id} " * row.context_tokens),
            },
        }
        for row in observations
    ]
    return {
        "protocol": "PDP-1",
        "evidence_class": "synthetic_development_measurement",
        "claim_boundary": "No registered RL-100, LongMemEval, Graphiti, provider, or own_P claim",
        "seed": seed,
        "source": "in-memory deterministic records generated by this module",
        "source_sha256": digest([_row_dict(row) for row in observations]),
        "observations": [_row_dict(row) for row in observations],
        "paired_outputs": paired_outputs,
        "paired_outputs_sha256": digest(paired_outputs),
        "measurements": {
            "D-09": {
                "candidate_budgets": BUDGETS,
                "composite_scores": composite,
                "truncation_rates": truncation,
                "selected": selected_budget,
            },
            "D-10": {"recall": dev_recall, "effective_fit_ratio": fit_ratio, "selected_k": primary_k},
            "D-11": {"paired_difference_mean": mean(present_diffs), "delta_pres": delta_pres, "n": len(present_diffs)},
            "D-12": {
                "paired_luar_difference_mean": mean(luar_diffs),
                "asr_reduction": asr_reduction,
                "delta_luar": delta_luar,
                "n": len(luar_diffs),
            },
            "D-13": h4.model_dump(mode="json"),
            "D-14": {
                "T_count": t_count,
                "G_count": g_count,
                "T_sd": stdev(present_diffs),
                "G_sd": stdev(luar_diffs),
                "strata": {"history-dependent": 25, "present-state": 25},
            },
            "D-21": {
                "replacement": "local_token_counted_graph_index",
                "included": False,
                "tokens": graph_tokens,
                "accounting": "whitespace_delimited_local_rule",
                "projected_cost_usd": replacement_graph_cost,
                "reason": "Graphiti service and provider are outside PDP-1",
            },
            "D-22": {
                "replacement": "local_history_replay",
                "included_history_count": history_count,
                "tokens_per_history": history_tokens,
                "cost_per_history_usd": replacement_history_cost,
                "sampling_seed": seed,
                "accounting": "whitespace_delimited_local_rule",
            },
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    value = run(args.seed)
    rendered = json.dumps(value, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()

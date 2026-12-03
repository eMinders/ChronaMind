"""Render the preregistered study from its two compact cell files."""

import json
import sys
from fractions import Fraction
from itertools import product
from pathlib import Path
from statistics import mean

from evaluation.pilot.ai_pg_paired import BATCHES, NOISE, SEEDS, USERS

POLICIES = (*BATCHES["baseline"], *BATCHES["candidate"])


def points(rate: Fraction) -> str:
    return f"{float(100 * rate):+.2f}"


def report(paths: list[Path]) -> str:
    rows = [json.loads(line) for path in paths for line in path.read_text().splitlines()]
    cells = {(r["seed"], r["user"], r["noise"], r["policy"]): r for r in rows}
    expected = set(product(SEEDS, USERS, NOISE, POLICIES))
    if set(cells) - expected or len(cells) != len(rows):
        raise ValueError("unexpected_or_duplicate_cells")
    out = [
        "# Paired PostgreSQL policy study",
        "",
        "Plan frozen in `00af1b5`. All results describe the four fixed invented seed–user cases only.",
        "",
    ]
    missing = sorted(expected - cells.keys())
    failures = [
        (key, r.get("failure", "undefined UM4")) for key, r in cells.items() if "failure" in r or not r["um4"][1]
    ]
    if missing or failures:
        return "\n".join([*out, "Overall rule inconclusive.", f"Missing: {missing}. Failed or undefined: {failures}."])
    out.extend(
        [
            "All 36 cells completed with defined UM4. Each cell scheduled 20 forms, 20 recommendations and 20 "
            "support decisions.",
            "",
            "## Matched cases",
            "",
            "Entries within each column give v1 / v2 / v3 in order. Accuracy counts are out of 20. Stale "
            "rates give stale actions / all personalized actions.",
            "",
            "| Seed | User | Regime | Forms correct | Stale rates | Recommendations accepted | Support correct |",
            "| ---: | --- | --- | --- | --- | --- | --- |",
        ]
    )
    coverage = True
    differences: dict = {}
    phases = {policy: {k: [0, 0] for k in ("0", "1", "2+")} for policy in POLICIES}
    exposure_patterns = set()
    for seed, user, noise in product(SEEDS, USERS, NOISE):
        triplet = [cells[seed, user, noise, policy] for policy in POLICIES]
        assert len({r["condition_sha256"] for r in triplet}) == 1
        assert len({tuple(r["observation_turns"]) for r in triplet}) == 1
        coverage &= len({r["personalized"][0] for r in triplet}) == 1
        for row in triplet:
            assert row["scheduled"] == [20, 20, 20] and sum(row["personalized"]) == row["um4"][1]
            exposure_patterns.add(tuple(row["personalized"]))
            if noise == "change":
                for phase, pair in row["change_form_phase"].items():
                    for i in range(2):
                        phases[row["policy"]][phase][i] += pair[i]
        correct = [" / ".join(str(r["correct"][i]) for r in triplet) for i in range(3)]
        rates = ", ".join(f"{r['um4'][0]}/{r['um4'][1]}" for r in triplet)
        out.append(f"| {seed} | {user} | {noise} | {correct[0]} | {rates} | {correct[1]} | {correct[2]} |")
        for i, j in ((1, 0), (2, 0), (2, 1)):
            for metric in ("accuracy", "UM4"):
                values = [
                    Fraction(r["correct"][0], 20) if metric == "accuracy" else Fraction(*r["um4"]) for r in triplet
                ]
                differences.setdefault((noise, metric, i, j), []).append(values[i] - values[j])
    out.extend(
        [
            "",
            "## Within-case differences",
            "",
            "Percentage points, expressed as the equal-case mean [minimum, maximum] across four matched "
            "pairs. Higher form accuracy and lower UM4 are favorable.",
            "",
            "| Regime | Metric | v2 − v1 | v3 − v1 | v3 − v2 |",
            "| --- | --- | ---: | ---: | ---: |",
        ]
    )
    for noise, metric in product(NOISE, ("accuracy", "UM4")):
        fields = []
        for i, j in ((1, 0), (2, 0), (2, 1)):
            vals = differences[noise, metric, i, j]
            fields.append(f"{points(mean(vals))} [{points(min(vals))}, {points(max(vals))}]")
        out.append("| " + " | ".join([noise, metric, *fields]) + " |")

    def delta(regime, metric, baseline):
        return mean(differences[regime, metric, 2, baseline])

    checks = {
        "Violation accuracy improves over v2": delta("violation", "accuracy", 1) > 0,
        "Violation accuracy loses at most five points versus v1": delta("violation", "accuracy", 0)
        >= Fraction(-1, 20),
        "Change UM4 falls below v1": delta("change", "UM4", 0) < 0,
        "Change UM4 exceeds v2 by at most one point": delta("change", "UM4", 1) <= Fraction(1, 100),
        "Consistent accuracy matches or exceeds both comparators": min(
            delta("consistent", "accuracy", b) for b in (0, 1)
        )
        >= 0,
        "Form exposure equals both comparators in every cell": coverage,
    }
    out.extend(
        [
            "",
            "## Frozen trade-off criteria",
            "",
            *[f"- {label} — {'pass' if value else 'fail'}." for label, value in checks.items()],
            "",
            f"Overall sample rule **{'met' if all(checks.values()) else 'missed'}**. G5b remains provisional.",
            "",
            "## Exposure and observation timing",
            "",
            "Observed personalized counts (forms, recommendations, support) across cells: "
            + ", ".join(str(p) for p in sorted(exposure_patterns))
            + ".",
            "",
            "Change-only stale personalized forms / personalized forms, pooled for the timing breakdown. "
            "Column 0 precedes the first change observation, column 1 is the first decision after a change "
            "observation, and column 2+ is later. The decision on a switch turn precedes ingestion and is "
            "scored against the earlier truth. Column 0 can have zero scheduled personalized forms.",
            "",
            "| Policy | 0 | 1 | 2+ |",
            "| --- | ---: | ---: | ---: |",
        ]
    )
    for policy, data in phases.items():
        out.append("| " + " | ".join([policy, *(f"{n}/{d}" for n, d in data.values())]) + " |")
    out.extend(
        [
            "",
            "The same W5 generator and form tasks underlie both seeds. The paired ranges describe "
            "heterogeneity across these timelines. There was no independent observer or population inference.",
            "",
            "## Reproduction",
            "",
            "From `core/memory-engine` with its offline CPython 3.12 environment and cached pgvector image, "
            "use fresh output paths.",
            "",
            "```bash",
            "bash scripts/run_ai_pg_paired.sh baseline /tmp/baseline.jsonl",
            "bash scripts/run_ai_pg_paired.sh candidate /tmp/candidate.jsonl",
            "PYTHONPATH=src:. uv run --no-sync python -m evaluation.pilot.ai_pg_paired_report "
            "/tmp/baseline.jsonl /tmp/candidate.jsonl",
            "```",
            "",
            "Each line of the raw JSONL records one cell. The three-element arrays use form, recommendation "
            "and support order. The `um4` and `change_form_phase` pairs give numerator and denominator. Each "
            "`observation_turns` list uses 0-based public ingestion turns.",
            "",
        ]
    )
    return "\n".join(out)


if __name__ == "__main__":
    print(report(list(map(Path, sys.argv[1:]))), end="")

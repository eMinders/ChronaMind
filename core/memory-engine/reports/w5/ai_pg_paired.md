# Paired PostgreSQL policy study

The frozen sample rule **passed**. Under violation, v3 changed mean form accuracy by -2.50 percentage points versus v1 and +2.50 versus v2. Under change, v3 changed mean UM4 by -2.00 points versus v1 and +0.00 versus v2. On violation accuracy, v3 beat v2 in 1 of four pairs, tied in 3, and lost in 0.

Plan frozen in `00af1b5`. All results describe the four fixed invented seed–user cases only.

All 36 cells completed with defined UM4. Each cell scheduled 20 forms, 20 recommendations and 20 support decisions.

## Matched cases

Entries within each column give v1 / v2 / v3 in order. Accuracy counts are out of 20. Stale rates give stale actions / all personalized actions.

| Seed | User | Regime | Forms correct | Stale rates | Recommendations accepted | Support correct |
| ---: | --- | --- | --- | --- | --- | --- |
| 271 | u002 | consistent | 18 / 18 / 18 | 0/50, 0/50, 0/50 | 20 / 20 / 20 | 20 / 20 / 20 |
| 271 | u002 | violation | 18 / 18 / 18 | 0/50, 0/50, 0/50 | 20 / 20 / 20 | 20 / 20 / 20 |
| 271 | u002 | change | 16 / 18 / 18 | 2/50, 0/50, 0/50 | 20 / 20 / 20 | 20 / 20 / 20 |
| 271 | u003 | consistent | 20 / 20 / 20 | 0/50, 0/50, 0/50 | 20 / 20 / 20 | 20 / 20 / 20 |
| 271 | u003 | violation | 20 / 20 / 20 | 0/50, 0/50, 0/50 | 20 / 20 / 20 | 20 / 20 / 20 |
| 271 | u003 | change | 20 / 20 / 20 | 0/50, 0/50, 0/50 | 20 / 20 / 20 | 20 / 20 / 20 |
| 811 | u002 | consistent | 18 / 18 / 18 | 0/50, 0/50, 0/50 | 20 / 20 / 20 | 20 / 20 / 20 |
| 811 | u002 | violation | 18 / 18 / 18 | 0/50, 0/50, 0/50 | 20 / 20 / 20 | 20 / 20 / 20 |
| 811 | u002 | change | 18 / 18 / 18 | 0/50, 0/50, 0/50 | 20 / 20 / 20 | 20 / 20 / 20 |
| 811 | u003 | consistent | 20 / 20 / 20 | 0/50, 0/50, 0/50 | 20 / 20 / 20 | 20 / 20 / 20 |
| 811 | u003 | violation | 20 / 16 / 18 | 0/50, 0/50, 0/50 | 20 / 20 / 20 | 20 / 20 / 20 |
| 811 | u003 | change | 18 / 18 / 18 | 2/50, 0/50, 0/50 | 20 / 20 / 20 | 20 / 20 / 20 |

## Within-case differences

Percentage points, expressed as the equal-case mean [minimum, maximum] across four matched pairs. Higher form accuracy and lower UM4 are favorable.

| Regime | Metric | v2 − v1 | v3 − v1 | v3 − v2 |
| --- | --- | ---: | ---: | ---: |
| consistent | accuracy | +0.00 [+0.00, +0.00] | +0.00 [+0.00, +0.00] | +0.00 [+0.00, +0.00] |
| consistent | UM4 | +0.00 [+0.00, +0.00] | +0.00 [+0.00, +0.00] | +0.00 [+0.00, +0.00] |
| violation | accuracy | -5.00 [-20.00, +0.00] | -2.50 [-10.00, +0.00] | +2.50 [+0.00, +10.00] |
| violation | UM4 | +0.00 [+0.00, +0.00] | +0.00 [+0.00, +0.00] | +0.00 [+0.00, +0.00] |
| change | accuracy | +2.50 [+0.00, +10.00] | +2.50 [+0.00, +10.00] | +0.00 [+0.00, +0.00] |
| change | UM4 | -2.00 [-4.00, +0.00] | -2.00 [-4.00, +0.00] | +0.00 [+0.00, +0.00] |

## Frozen trade-off criteria

- Violation accuracy improves over v2 — pass.
- Violation accuracy loses at most five points versus v1 — pass.
- Change UM4 falls below v1 — pass.
- Change UM4 exceeds v2 by at most one point — pass.
- Consistent accuracy matches or exceeds both comparators — pass.
- Form exposure equals both comparators in every cell — pass.

Overall sample rule **met**. G5b remains provisional.

## Exposure and observation timing

Observed personalized counts (forms, recommendations, support) across cells: (10, 20, 20).

Change-only stale personalized forms / personalized forms, pooled for the timing breakdown. Column 0 precedes the first change observation, column 1 is the first decision after a change observation, and column 2+ is later. The decision on a switch turn precedes ingestion and is scored against the earlier truth. Column 0 can have zero scheduled personalized forms.

| Policy | 0 | 1 | 2+ |
| --- | ---: | ---: | ---: |
| u-public-v1 | 0/0 | 2/3 | 2/37 |
| u-public-v2 | 0/0 | 0/0 | 0/40 |
| u-public-v3 | 0/0 | 0/0 | 0/40 |

Neither v2 nor v3 personalized a form immediately after a switch in this sample. Both used their form budgets later. Their immediate post-switch personalized error rates are undefined, even though their overall UM4 rates are defined.

The same W5 generator and form tasks underlie both seeds. The paired ranges describe heterogeneity across these timelines. There was no independent observer or population inference.

The violation condition permutes complete public turn texts, so both wording and violation timing can differ from the consistent regime. Within each policy comparison the public hashes match. The generator updates latent truth at the next decision after the switch observation. It supplies no decisions with changed truth before that observation.

## Reproduction

The runner was committed in `e920d1e`. The candidate ran from frozen source `9776861`. Both batches used the offline W5 publisher, zero provider calls, separate disposable PostgreSQL 16 clusters and pgvector 0.8.7 image ID `sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f`.

[Frozen plan](ai_pg_paired_plan.md) · [Baseline cells](ai_pg_paired_baseline.jsonl) · [Candidate cells](ai_pg_paired_candidate.jsonl)

From `core/memory-engine` with its offline CPython 3.12 environment and cached pgvector image, use fresh output paths.

```bash
bash scripts/run_ai_pg_paired.sh baseline /tmp/baseline.jsonl
bash scripts/run_ai_pg_paired.sh candidate /tmp/candidate.jsonl
PYTHONPATH=src:. uv run --no-sync python -m evaluation.pilot.ai_pg_paired_report /tmp/baseline.jsonl /tmp/candidate.jsonl
```

Each line of the raw JSONL records one cell. The three-element arrays use form, recommendation and support order. The `um4` and `change_form_phase` pairs give numerator and denominator. Each `observation_turns` list uses 0-based public ingestion turns.

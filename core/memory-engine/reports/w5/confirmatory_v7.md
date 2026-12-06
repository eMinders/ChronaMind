# Suite P confirmatory edition v7 — own_P_prospective_v7

**Verdict: adverse. G5 is not met by this edition.** Eleven of the twelve conjunctive conditions pass;
`candidate_far` fails. The failure is traced below to a comparison defect rather than to a wrong
abstraction, which is recorded rather than argued away, and it is why a fresh edition (v8) was run
instead of re-scoring this one.

## The edition

| Field | Value |
| --- | --- |
| Edition | `own_P_prospective_v7` |
| Scenarios | 384 |
| Publishing revision | `7640f98` — every cell published from it |
| Commitment | `grid_sha256 ad7fa81d…` over 6,912 rows, taken 2026-12-05T22:50:20Z, before the sealed read |
| Traces bound | 768 (one per scenario arm), `traces_sha256 22b94169…` |
| Completion | `gpt-6-luna` via `https://api.pateway.ai/v1/chat/completions` |
| Embedding | `gemini-embedding-2`, 1024 dimensions |
| Credentials | 10 chat keys (independent buckets), 3 embedding keys (separate projects) |
| Publishing | 12 shards, one disposable database each, 6,106 physical posts |

## The verdict as recorded

| Condition | Result |
| --- | --- |
| refutation_1, refutation_2, refutation_3 | pass |
| flip, recovery, base_rate_null, block_permuted_null | pass |
| negative_control, lifetime, dependence | pass |
| paired_precision | **pass** — `+0.4822` (95% CI `[0.4554, 0.5087]`), 307 positive / 3 negative / 56 ties over 366 paired scenarios, raw sign-flip `p = 9.9999e-06` (Monte Carlo, 100,000 permutations, zero extreme draws), F3 Holm `S9 = 4.99995e-05` |
| candidate_far | **fail** — 14 of 384 scenarios affected, incidence `0.036458`, incidence upper `0.060415`, ratio upper **`0.277956`** against the pre-declared ceiling `0.05` |

`status = "adverse"`, `undefined = []`, `statistical_success = false`, `release_authorized = false`.
The bound was re-derived independently from the published counts (Clopper–Pearson by bisection on the
binomial tail, not the scorer's implementation) and reproduces `0.060415` and `0.277956` exactly.

## What the 14 actually were

The seal was open before this was examined, which is why it is a diagnosis and not a re-scoring. Of the
14 scenarios the scorer marked as admitting a non-gold predicate, **all 14 admit the gold relation and
differ only by capitalisation**:

| Scenario | Admitted | Sealed gold |
| --- | --- | --- |
| `p0015` | `The shutter opens` / `The vent clears` | `the shutter opens` / `the vent clears` |
| `p0131` | `The shutter opens` / `the output rises` | `the shutter opens` / `the output rises` |
| `p0303` | `The valve cools` / `The meter steadies` | `the valve cools` / `the meter steadies` |
| … | 11 more, same shape | … |

Re-classified with case, whitespace and a trailing full stop folded, the same committed cohort yields
**0 affected of 384**. No genuinely different relation was admitted by the semantic arm.

The classifier compared raw strings against a vocabulary the study calls canonical. A model writes in
sentences, so it capitalises; the comparison therefore measured sentence case rather than whether the
engine found the relation. That is a defect in the implementation of the criterion, not a change to the
criterion — but the fix was motivated by seeing this result, so **it may not be applied to this
cohort's verdict**. v7 stands as `adverse`, and the corrected comparison is judged by a fresh
prospective edition (`own_P_prospective_v8`, revision `a272ee6`).

## What this edition does establish

- The pipeline completes: 384/384 cells, a commitment over the exact grid, 768 bound traces, a sealed
  read, a scored verdict, and a retained audit — all at one revision.
- Ten chat keys are ten independent buckets: 139 accepted calls per minute measured over three minutes
  with zero refusals, versus 5.1 per minute and 58% refusals on one key. The edition published 6,106
  posts with 104 retries and no rate-limit loss.
- The paired contrast is large and unambiguous even under the defective comparison: the semantic arm
  beats `X-freeform` by `+0.4822`.
- The engineering hardening requested by the independent review held: the commitment refused to exist
  until every cell was `predicted`, the exact 384 × 2 × 9 grid was verified, and each of the 768 traces
  was checked against the edition, package, principal, arm and its leading slots.

## Provenance boundary

Delegated autonomous execution under `V2-D130`. The publisher retains the traces; the observer signs
what the publisher produced; custody is one local container. The repository's own review of the
machinery (this session, independent model) found that program order enforces commitment before the
sealed read while the filesystem does not keep the publisher away from the sealed partition, so the
claim is about what the code does, not about what an untrusted process could not have done.

## Evidence, now committed

This edition's score record and prediction grid were host-only when the report was written. They are now committed so the
adverse verdict can be checked without the host: `g5_v7_p_scores.json.gz` (score record, 17 keys) and
`g5_v7_grid.json.gz` (6,912 rows). Its **partitions** remain host-local and are not committed, so the split cannot be
re-hashed here — the same limitation recorded for `own_U_prospective_v2`, and a reason this report is evidence of an
adverse result rather than a reproducible edition.

The verdict is unchanged and must not be recomputed: `candidate_far` failed with 14 affected of 384. The comparator fix
that followed was motivated by seeing this result, which is exactly why this edition is judged by the fresh prospective
`own_P_prospective_v8` instead of being re-scored.

# Suite P confirmatory edition v8 — own_P_prospective_v8

**Verdict: success. All twelve conjunctive G5 conditions are true, `undefined = []`, `adverse = []`.**
The commitment was taken over the prediction grid before any sealed byte was read, and the bound was
re-derived independently from the published counts.

This is the edition that decides G5. `own_P_prospective_v7` scored adverse on the same design because of
a comparison defect, documented in [the v7 record](confirmatory_v7.md); the fix was motivated by that
result, so it is judged here on a fresh prospective cohort rather than by re-scoring v7.

## The edition

| Field | Value |
| --- | --- |
| Edition | `own_P_prospective_v8` |
| Scenarios | 384 — the frozen cohort size. The bound first clears 0.05 at **353** (0.049964 at 353, 0.050107 at 352, all scenarios admitting and zero affected), so 384 carries only a small margin |
| Publishing revision | `a272ee6` — the revision the commitment was taken at, and the only revision of the evaluation and source trees between publication and scoring |
| Commitment time | 2026-12-06T00:57:51Z, before the sealed read |
| Generation | `be1dcc9f…` · public `768c8656…` · sealed `1630b61a…` · package `dd490080…` |
| Prediction grid | `dcdb7ec5…` over **6,912 rows** (384 scenarios × 2 arms × 9 steps) |
| Bound traces | **768** (one per scenario arm), `traces_sha256 4c45635c…` |
| Provider plan | `f5d3f89b…` — 10 chat credentials, 3 embedding credentials, 0.5 s per-key spacing |
| Completion | `gpt-6-luna` at `https://api.pateway.ai/v1/chat/completions`, temperature 0, seed 20261204 |
| Embedding | `gemini-embedding-2`, 1024 dimensions |
| Ledger | 6,280 posts (6,255 settled), 5,857 provider request ids, 25 retries, 10 chat keys and 3 embedding keys used, `$1.31758284` at the reference tariff |

## The verdict

| Condition | Result |
| --- | --- |
| refutation_1, refutation_2, refutation_3 | pass |
| flip, recovery, base_rate_null, block_permuted_null | pass |
| negative_control, lifetime, dependence | pass |
| **paired_precision** | **pass** — `P − X-freeform = +0.5235` (95% bootstrap CI `[0.5018, 0.5447]`), 328 positive / 0 negative / 41 ties over 369 paired scenarios; raw sign-flip `p = 9.9999e-06` (zero extreme draws in 100,000 permutations); F3 Holm-adjusted `S9 = 4.99995e-05` (`S10–S13 = 1.0` as preregistered) |
| **candidate_far** | **pass** — `0` affected of 384 with 369 admitting; incidence `0.0` (upper `0.009560`), ratio upper **`0.048667 <= 0.05`** |

`status = "success"`, `statistical_success = true`, `release_authorized = false`,
`evidence_provenance = "requires_external_custody_record"`.

**The FAR condition has almost no headroom, and the record should say so.** A single false admission
moves the ratio upper bound to `0.070775`, which fails. The cohort size of 384 was chosen precisely
because 353 is the first count that clears the ceiling at zero affected scenarios; this edition sits at
0.0487 against 0.05, and one wrong abstraction would have closed the gate the other way. That is the
designed sensitivity, not a margin to be read as robustness.

## Independent verification

The bound was recomputed without the scorer: Clopper–Pearson by bisection on the exact binomial tail,
then the same four-slot ratio construction. It reproduces `incidence upper = 0.009560` and
`ratio upper = 0.048667`. The counts are internally consistent (`estimate = 0/369`, `incidence = 0/384`),
and `git diff --stat a272ee6..<commitment revision> -- core/memory-engine/evaluation core/memory-engine/src`
is empty, which shows the two revisions named here are the same tree; it does **not** by itself show which
revision each individual publisher process was running, because the per-cell records carry no revision. The claim of
one revision therefore rests on the commitment naming `a272ee6` as `HEAD` at commitment time, plus this empty diff, plus
the absence of any later edit to the evaluation or source trees before scoring — not on per-cell provenance.

## What made the difference from v7

v7 scored adverse on `candidate_far` with 14 affected scenarios. Every one of those 14 admitted the
sealed gold relation and differed only by capitalisation (`The shutter opens` vs `the shutter opens`),
because the classifier compared raw strings against a vocabulary it calls canonical. The comparison now
folds case, whitespace and a trailing full stop and nothing else: different relations still differ, and
two slots naming the same relation still collapse to one duplicate. All other conditions were already
passing in v7, including the paired contrast.

## Provenance boundary

Delegated autonomous execution under `V2-D130`, not independent human review. Two limits are specific to
this edition and must not be read past:

- **The observer was not signed for v8.** The retained audit carries
  `observer_allowed_signers_sha256 = 0000…0000`, and the runner invoked `_score` directly rather than the
  signed custody entry point. The audit therefore establishes which bytes the scorer read; it does not
  carry an independent signature over them.
- **The trace digests were recorded but not re-checked when v8 scored.** The commitment bound 768 trace
  digests, and the comparison that refuses a changed trace was added afterwards (`2a0a119`). No evidence
  suggests the traces changed — re-scoring the committed cohort under the final scorer reproduces every
  number and passes that check — but the recorded verdict did not itself verify them at scoring time.

The publisher retains the traces rather than an independent party capturing them, and custody was one
local container on one host. An independent review of this machinery ran in the same session and
found that program order enforces commitment-before-sealed-read while the filesystem does not keep the
publisher away from the sealed partition, that the commitment previously did not bind the traces its grid
rests on (fixed here), that the commit path had a check-then-write race (fixed here), and that a short
cell could commit a grid the reader would reject after gold was open (fixed here). Those repairs are part
of the machinery this verdict rests on and are covered by their own controls.

External authorization and independent eligibility sign-off remain outside this record and are not
implied by it.

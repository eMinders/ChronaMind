# Suite P confirmatory edition v6 — own_P_prospective_v6

**Status: publication unfinished, no commitment, no verdict. G5 remains unproven.** This record is
what the edition measured and why it stopped where it did. Nothing here is a gate result, and the
absence of a result is the finding: the available completion provider cannot serve an edition of this
size in a practical window.

## What this edition is

A fresh prospective cohort of 384 scenarios from the frozen generator, published from one code
revision, scored through the sealed reader against a commitment taken before the sealed bytes are
opened.

| Field | Value |
| --- | --- |
| Edition | `own_P_prospective_v6` |
| Scenarios | 384 — the smallest count at which `far_limit(0, N, N)` clears 0.05, which it first does at 353 |
| Publishing revision | `52db2a1` — every cell of this cohort was published from it |
| Generation | `generation.json` in the run root; plan digest `1dfbb51c…`, public `3c630730…`, sealed `68804bde…` |
| Completion endpoint | `https://api.pateway.ai/v1/chat/completions`, model `gpt-6-luna` |
| Embedding | `gemini-embedding-2`, 1024 dimensions, three keys rotated per physical attempt |
| Schedule | `discovery_passages=4`, `proposal_groups=3`, 40 support, 136 held, 10 control |
| Temperature / seed | 0 / 20261204 as the signed plan declares — and see the reproducibility finding below |

## Where it stands

| Observation | Value |
| --- | --- |
| Cells holding a decision | 270 of 384 |
| Cells without a decision | 114, each listing its cause in `reports/w5/g5_v6_cell_reasons.json.gz` |
| Cause: database connection lost to this run's own rebuilds | 78 |
| Cause: completion endpoint refused after four attempts | 27 |
| Completion rows | 6,029 responses: 4,762 accepted, 1,267 refused (429) |
| Retry rows | 1,083 |
| Embedding credentials used | 3 of 3 |

The publication continues one shard at a time, so these counts move; `reports/w5/g5_v6_cell_reasons.json.gz`
is the snapshot, and `summary.json` in the run root is authoritative once the edition ends. **No
commitment has been taken, no sealed byte has been read, and no score exists.** A cell count is not a
verdict, and this edition must not be cited as one.

One reading note: this document was committed after the cells were published, so the commitment — if
the edition reaches 384 — will record a later revision than `52db2a1`. That is a reports-only
difference and it is checkable: `git diff --stat 52db2a1..<commitment revision> -- core/memory-engine/evaluation core/memory-engine/src`
must be empty, and if it is not, the single-revision claim does not hold and the edition is void.

## Why G5 is still unproven: the provider's real capacity

The endpoint advertises 300 requests per minute. Measured, it admits roughly one or two at a time
(`reports/w5/g5_v6_provider_capacity.json.gz`):

| Mode | Calls | Accepted | Refused | Rate |
| --- | --- | --- | --- | --- |
| Sequential, uncontended | 12 | 12 | 0 | 5.1 calls/min |
| 4 concurrent | 20 | 7 | 13 | refusals immediate |
| 8 concurrent | 24 | 2 | 22 | refusals immediate |
| 12 shards, 15 min window | 221 | 93 | 128 | 58% refused |

The refusals return immediately with `Retry-After: 11`, so this is an admission limit, not a rate
window — and the `x-ratelimit-remaining-tokens` header stays constant at 6,139,896 across consecutive
calls, so the advertised token budget does not describe the service either. Concurrency therefore buys
nothing: it converts wait time into refusals, and each refusal costs eleven seconds of backoff.

One scenario needs 15–21 sequential completion calls plus one batched embedding call. A 384-scenario
edition therefore needs roughly **8,400 completion calls**. At the measured 3–5 accepted calls per
minute that is **30 to 45 hours** of provider time, of which about fifteen remain outstanding. The
earlier editions are not comparable: they ran against a different endpoint with a single key at 10
requests per minute and ~2 s latency, where the same edition took 153 s per scenario.

**This is the fourth consecutive external blocker on the same gate**, and the record should name them
together because they are the actual obstacle to W6: a 10 requests/minute key (v3), a shared 429 ladder
that shortened its own backoff (v4–v5), a free-tier daily embedding quota of 1,000 requests (v5→v6
first attempt), and now an admission limit of one to two concurrent requests on the only remaining
chat provider.

## What the run did establish

These are engineering results, not gate results.

**The instrument now classifies every lost scenario.** A cell records the check that discarded the
generation and the provider call that failed inside it. Before this, four different faults all
reported the same `incomplete_primary_generation`, which is how the first two attempts of this cohort
were wasted.

**The rubric contradicted its own schema, and that is fixed.** The four-state rubric admits
`outside_context`, which has no span to quote, while the output schema demanded a quote of at least
two characters that appears in the passage. A rubric-legal answer was therefore rejected as an invalid
document and, at temperature 0 against a provider that sometimes repeats itself, discarded with the
whole scenario. Evidence states still require a grounded span; a span that is present must still be
found in the passage.

**One malformed span no longer costs a scenario.** Grounding moved into the bounded retry ladder that
already covered documents outside the frozen schema, so a paraphrased quote costs one attempt and is
recorded as `invalid_output`/`ungrounded_quote` instead of killing the generation. Measured effect: the
scenario-loss rate fell from 13.6% to 1.5% on a calibration edition, and the ungrounded-quote retries
are visible in the ledger rather than invisible in a failure count.

**A cohort can be published by several processes without sharing state.** Each scenario has its own
database, scope, ledger and trace; `W5_SHARD` names a positional slice fixed at launch, so which
process published a cell cannot depend on how another cell turned out.

**Embedding rotation works end to end.** Three keys, one spacing clock each, round-robin shared per
endpoint, and a 429 on one key hands its retry to another. The ledger records only the credential
ordinal, and reconciliation counts chat and embedding credentials separately.

## Two things the record must not hide

**The relay is not reproducible.** Identical requests return different documents: the same score
request produced `{"state":"outside_context","quote":"When the awning folds, the lamp dims."}` and then
`{"state":"outside_context","quote":""}` twice. The plan declares `temperature: 0` and a fixed seed;
this endpoint does not honour them observably. That does not bias a paired contrast — both arms meet
the same provider and the scenario is the resampling unit — but it means this edition's answers are not
reproducible by re-running it, and no claim that they are may be made.

**The relay bills a preamble the plan did not describe.** Every completion reports roughly 3,440 prompt
tokens that the edition did not send, cached and constant, scaling with the caller's input on top of
that. The signed input bound was raised to cover it and the budget scaled with it. The preamble is
identical for both arms, so it cancels in the paired contrast; it is recorded because a reader is
entitled to know the model was addressed through a wrapper the frozen plan does not describe, and
because a malfunctioning wrapper is not distinguishable from a malfunctioning model from here.

**Several failures were self-inflicted.** 78 of the 114 cells without a decision lost their database
connection to this run's own container rebuild and to two shard processes that dropped each other's
database because the launcher polled for a transient unit that had not yet started. Those cells were
never fairly attempted; the current chain gives each launch its own database and runs shards strictly
one at a time.

## A defect this edition surfaced but did not fix

`chronamind_cognition.pipeline` builds an `infer` call's source list from **every scored row**
(`sources = [item.artifact_id for item in candidate.evidence]`), and `relation_ledger` rejects a source
whose `predicate.observation(...)` is `None` with `relation_source_mismatch`. An `outside_context` row —
a fact that is not about the predicate — therefore fails the whole call when it appears alongside
supporting facts. The correct source list is `candidate.proposal_sources`, the rows that proposed the
relation, but changing it moves what the engine accepts and needs its own decision entry and controls
under this repository's engine rules. It is recorded here as a tracked follow-up rather than fixed
inside a gate publication. It does not affect this suite: `discover()` reads `Generation.candidates`
directly and never issues `infer`.

## What would close this gate

One of:

1. **Time.** About fifteen hours of the current endpoint at ~5 accepted calls per minute, if it stays
   available. The chain continues one shard at a time and will commit, score and report only if all 384
   cells hold a decision.
2. **A completion provider that admits concurrent requests** — one that can sustain the ~8,400 calls of
   a 384-scenario edition in a few hours. The frozen methodology, cohort size, seeds, prompts,
   procedures and gate arithmetic are unchanged; only the transport would move.
3. **A measured reduction in per-scenario calls**, which would be a methodological change and therefore
   a dated amendment, not a silent optimisation.

Until one of those happens, **G5 stays open and W6 entry stays blocked**, and #75 stays open.

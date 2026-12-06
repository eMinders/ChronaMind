# W5 confirmatory edition v3: real providers, a measured U verdict, a P gate blocked on throughput

**Suite U passed its mechanical conjunction on real PostgreSQL. The G5 confirmatory gate is not
established: the P suite reached one published scenario of 384 and was superseded, and the edition
that replaces it was still publishing when this record was written.** Nothing here is a claim that
an unfinished run succeeded, and nothing here upgrades the delegated provenance of either suite.

The design is preregistered in [`W5_CONFIRMATORY_V3.md`](../../evaluation/pilot/W5_CONFIRMATORY_V3.md)
under `V2-D134`, which records that the Project Owner accepted AI-role execution and that it is **not**
independent human review. This record states the outcomes, the arithmetic that blocked one suite, and
the two engineering findings it closed.

| | Suite P (G5) | Suite U (G5b) |
| --- | --- | --- |
| Edition | `own_P_prospective_v5` (supersedes `v3` and `v4`) | `own_U_prospective_v2` |
| Provider traffic | CoArena `gpt-6-luna` + Gemini Embedding 2 | none (frozen local model) |
| Sample | 384 scenarios × 2 arms | 24 users × 3 noise regimes × 7 arms = 504 cells |
| Published | in flight when this record was written: `v4` stopped at 16 of 384 with 3 failed, `v5` publishing with 0 failed so far | 504 of 504, 0 failed |
| Committed | not yet | `b92eeff19e49d26d782944209d64de763c75100081aa0aef890543889e08f91c`, 34,272 rows |
| Scored | not yet | `status = "success"`, 11/11 conditions, `undefined = []`, `adverse = []` |

## Suite U: the G5b outcome as measured

The 504 cells ran as isolated ChronaMind PostgreSQL principals on real PostgreSQL 16 with forced RLS.
The publisher committed 34,272 decision rows before the scorer opened the sealed partition. Every
condition the frozen decision rule tests came back true, and no metric was undefined.

| Condition | Observed result |
| --- | --- |
| S14, personalized forms against `X-nomodel` | `P-10` gained **47.36** points (95% user-bootstrap interval 45.83–48.75), 24/24 users positive, Monte Carlo sign-flip `p = 1.0e-5` (the permutation floor, `1/(100000+1)`; with 24 nonzero clusters the sampler is used rather than exact enumeration, whose two-sided value would be `2/2^24 = 1.19e-07`), Holm-adjusted `p = 6.0e-5`. |
| S14, personalized forms against `X-static` | **48.26** points (44.72–51.74), 24/24 positive, Holm-adjusted `p = 6.0e-5`. |
| S15, accepted recommendations | **87.50** points (79.17–95.83), 24/24 positive, Holm-adjusted `p = 6.0e-5`. |
| S15, correct precedent support | **100.00** points (100–100), 24/24 positive, Holm-adjusted `p = 6.0e-5`. |
| S16–S19 | Zero difference between the two reflective arms at the conventional threshold, `p = 1.0`. The comparison is undefined-by-design on these cohorts, exactly as frozen. |
| UM4, change minus consistent | Estimate **0.000**, interval **[0.000, 0.000]** ≤ 0.02, defined for 24/24 users. `P-10` recorded **0** stale personalizing actions in all three regimes. |
| UM8, dissent with re-derivation | In **each** regime: `P-10` targeted 24 corrections and re-derived **0** of 168 cycles; `X-nosticky` targeted 24 and re-derived **168 of 168**. Recorded lift evidence: 0. |
| UM10, personalization budget 0 → 5 | +5.0 exposures per user-regime and **+25.00** points of utility (25.00–25.00). |
| UM10, budget 5 → 10 | +5.0 exposures and **+22.36** points (20.83–23.75). |
| Diversity | All 72 user-regime traces offered ten cool and ten warm option categories with zero abstentions. |

### Counts across the seven arms

Forms are out of 480 per regime (24 users × 20 scored choices); recommendations and support decisions
are out of 480 per regime. An abstention remains a scheduled opportunity.

| Arm | Forms correct, consistent | violation | change | Accepted recommendations | Correct support | UM4 stale / personalizing, change |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `P-0` | 216 | 216 | 216 | 480 | 480 | 0 / 960 |
| `P-5` | 336 | 336 | 336 | 480 | 480 | 0 / 1080 |
| `P-10` | 456 | 440 | 434 | 480 | 480 | 0 / 1200 |
| `X-nomodel` | 216 | 216 | 216 | 0 | 0 | 0 / 0 |
| `X-static` | 264 | 264 | 107 | 480 | 0 | **242 / 1440** |
| `X-asserted-only` | 216 | 216 | 216 | 60 | 0 | 0 / 120 |
| `X-nosticky` | 456 | 440 | 434 | 480 | 480 | 0 / 1200 |

Two numbers in that table are the point of the study. Between the consistent and the change regime
`X-static` falls by 157 forms of 480 (264 → 107) while accumulating 242 stale personalizing actions;
`P-10` falls by 22 (456 → 434) and accumulates none. The `P-10` and `X-nosticky` rows are identical on
every accuracy count, which is what the design intends: the two arms differ only in whether a corrected
fact is re-derived when it returns, not in how well they answer.

### What this verdict is not

It is a confirmation of the **mechanical** conjunction on this cohort. It is not an external
verification. Publisher, observer and scorer are separate processes and databases inside one
administrative domain and one operator session (`V2-D134`). The audit is unsigned
(`observer_allowed_signers_sha256 = 0`), traces are publisher-retained, and
`evidence_provenance = "requires_external_custody_record"`. The suite makes no provider calls, so it
says nothing about external model behaviour; that is Suite P's job.

## Suite P: why the gate is blocked, with the arithmetic

### The sample size was fixed by the gate, not by budget

`far_limit` in [`w5_design_rehearsal.py`](../../evaluation/pilot/w5_design_rehearsal.py) is
`min(1, 4·cp_upper(affected, total, 0.0125) / lower)`. With zero affected scenarios and every scenario
admitting, that reduces to `4·(0.0125^(−1/N) − 1)`:

| Scenarios | Candidate ratio upper bound | Against the 0.05 ceiling |
| ---: | ---: | --- |
| 120 | 0.148767 | unreachable — zero attainable probability of passing |
| 352 | 0.050107 | fails |
| **353** | **0.049964** | first count that clears |
| **384** | **0.045908** | the frozen edition, with margin |
| 384, one false admission | 0.066762 | fails by 34% |

The edition tolerates **no** false admission, and that is a property of the design rather than a power
compromise. Recomputation on this branch gives 6.676% for one affected scenario at 384, where the
preregistration states 6.88%; 6.88% is the value at 377 of 384 admitting, so the frozen sentence
mis-states the perfect-data-plus-one-false-admission case by 0.2 points. The conclusion — one false
admission fails the gate — is unchanged. The value is corrected here rather than edited into the
preregistration, which is frozen.

### The measured cost of one scenario

The v3 P launch published exactly one scenario (`p0000`) before it was stopped, and its ledger
reconciles without gaps. That single cell, at the key's 10 requests per minute, measured:

| Quantity | Value |
| --- | --- |
| Physical requests per scenario | **19** (2 arms: 16 for `P` = 1 embedding + 3 proposals + 12 scores, 3 for `X-freeform`) |
| First to last transmission | 106.1 s |
| Whole scenario, including engine work | **153 s** |
| Inter-request gap, median | 6.2 s (the signed minimum, observed exactly) |
| Responses | 38 of 38 HTTP 200, zero 429, zero retries |
| Settled cost at reference tariff | $0.00169146 for 2,938 input + 5,069 output tokens |

Extrapolated over 384 scenarios: **7,296** physical requests, a pacing floor of **11.24 h**
(17 gaps × 6.2 s × 384), and a measured **16.32 h** at the observed wall time. The runner's own
execution window is `W5_RUN_HOURS = 10`, which at 153 s per scenario admits **235** scenarios — and a
cell that finds the window closed records `failed`, which `p_grid` then refuses to commit. The edition
therefore had zero probability of closing for a reason that has nothing to do with the model.

That is the whole blocker: the design needed one key to serve 7,296 requests at 10 per minute.

### Two superseding editions, and what the first one taught

The Project Owner supplied four further credentials for the same provider and model. The transport
rotates them round-robin per physical attempt and keeps **one spacing clock per credential**. The
per-key allowance was measured before use: eight consecutive posts on one key succeeded and the ninth
returned HTTP 429; four keys interleaved returned HTTP 200 with distinct `x-request-id` receipts and the
pinned model echoed on every response; and four keys sustained **40 requests/minute for a full minute
with zero refusals**, which is 10 per key and confirms the buckets are independent.

**`v4` was run at that ceiling and stopped.** It published 16 scenarios and recorded **3 failed**
(`p0011`, `p0016`, `p0017`). The ledger of one shows the mechanism, and it is not a model failure: a
`score` call received HTTP 429 on **four consecutive attempts, each on a different credential**, with
`Retry-After` of 4, 3 and 2 seconds, and the fourth attempt raised `provider_http_error`. Two defects
produced it.

1. The envelope sat at ~97% of each key's allowance (6.2 s per key ≈ 9.7 requests/minute; four keys
   ≈ 39/minute against a measured 40). At that utilisation the buckets are emptied by construction, so
   every credential tips at the same moment — rotation buys nothing when all four are saturated.
2. `Retry-After` **shortened** the transport's own exponential backoff instead of only bounding it
   below. Honouring 4, then 3, then 2 seconds spent the whole four-attempt ladder in nine seconds
   against a per-minute bucket, so the one thing that would have refilled it — waiting — never
   happened.

A failed cell is permanent, and three of nineteen is a rate at which no edition can commit. Both
defects are fixed: `Retry-After` is now a **floor**, so the delay is the larger of the provider's
advice and the backoff and the ladder spans 10 + 20 + 40 = 70 s, longer than the window it must
outlast; and the per-credential spacing is 10 s, which is 6/minute per key and ~24/minute in aggregate
— 60% of the measured ceiling rather than 97%. The transport refuses a repeated credential and one that
also serves the embedding endpoint, and records only the credential ordinal: no token is written
anywhere. The `v4` run directory is retained unmodified as an abandoned-attempt record, like the
120-scenario draft before it.

**`v5` is the edition that may be scored.** What did not change across either supersession: provider,
model, sampling parameters, prompts, admission procedures, the 384 scenarios, the fixture, the gate
arithmetic and the decision rule. What changed: the number of paced credential calendars, the interval
between one credential's requests, and one retry rule. All three sit inside the frozen provider plan, so
each change produced a new edition rather than an edited one, and each is recorded as a dated deviation
in the preregistration instead of being folded into its body.

Measured on `v5`: 60–72 seconds per scenario against 153 s for a single key, which puts 384 scenarios at
six to seven hours inside a 14 h window.

### A third defect: an answer that settled and still could not be used

`v5` then stopped itself after 2 of 18 published scenarios failed (`p0005`, `p0010`) with a bare
`ValueError`. The ledgers localise it and, as with the 429, it is not a model failure: **every** posted
request settled, no call was left unreconciled, and no ledger held more than two schema violations, so
neither the transport nor the four-attempt schema budget had expired. The failure was raised *after*
settlement, by the code that inspects an accepted answer — a response whose `finish_reason` was not
`stop`, or that carried no single completion, killed the cell outright because those two checks sat
outside the bounded schema retry. That is a classification defect rather than a protocol decision, since
a truncated document is a structurally invalid document and the design already bounds those at four
attempts. Both now cost a schema attempt, are recorded as `document_violation` with their code and
never the document, and four in a row still fail the call.

The two cells produced no decision, so the edition's own rule permits re-attempting them: their partial
ledgers were moved aside with their digests and the publication resumed. **That means `v5`'s cells were
published under two code revisions and one frozen plan.** The cohort, seeds, prompts, procedures, sample
size and gate arithmetic are identical; what changed is how an unusable answer is classified. The
prediction commitment records the revision at which publishing finished, and this paragraph is the
record of the split rather than a claim that it did not happen.

### The residual failure rate, and what it costs

After both fixes the edition still loses the occasional scenario, and the reason is now named rather
than guessed. Four of roughly 117 scenario-attempts failed. Two (`p0005`, `p0010`) were the unusable
answer described above, which is fixed. The other two failed **after** all sixteen of the `P` arm's
calls had settled and **before** the `X-freeform` arm sent anything, which localises them without
ambiguity to the one thing that runs between the two arms:
`discover` raises `incomplete_primary_generation` when the engine's candidate generation *abstains* on
that scenario. A recorded failure message now confirms it on the later of the two (`p0106`).

That is not flakiness and not a transport defect: on that scenario the engine produced no candidate to
verify, and the publisher has no way to record a suite-level abstention, so the cell is lost. The same
thing very likely happened to `p0045`, whose ledgers have exactly that shape. Every failed attempt was
re-attempted and every re-attempt succeeded, which is the design's own rule: a cell is re-attempted only
while it has produced **no decision**, and a failed cell is never replaced. The partial ledgers of every
re-attempted cell are retained with their digests. At the observed rate an edition of 384 scenarios
should lose roughly eight cells to this, and a scenario that abstains twice would be unavailable —
which is a fact about the pipeline that a confirmatory record has to carry, not something to retry
until it disappears quietly.

That policy has a price that must be stated: because a failed attempt yields no outcome, re-attempting
until a cell produces one is selection on an *infrastructure* failure and not on the result, but a
scenario whose model proposals the engine rejects may be systematically harder, so the 384 cells are
not a strictly random draw from the generator. At the observed rate the effect is bounded by a few
percent of cells and no arm is favoured by construction — the failure happens before either arm's
scenario probe in two of the three cases — but it is a limitation of this edition and not a footnote to
be dropped.

### The blocker that outlasted the others: a free-tier daily embedding quota

Once the transport defects were fixed, the run failed five more scenarios in a burst — and the burst
is not the same failure. Those cells died with the same `incomplete_primary_generation` message, but
the ledgers show what actually happened: four consecutive `embed` attempts were refused with HTTP 429
and a `Retry-After` of 90 seconds, which is the capped value the transport will wait. The candidate
generator treats an unusable embedder as "no candidates", so it abstains, and the cell is lost with a
message that names the wrong layer. A direct probe names it correctly:

> `RESOURCE_EXHAUSTED` — *Quota exceeded for metric:
> generativelanguage.googleapis.com/embed_content_free_tier_requests, limit: 1000, model:
> gemini-embedding-2 … Embed content requests per day limit exceeded on Free Tier. Please retry in
> 5h41m.*

The free tier allows **1,000 embedding requests per day**. This edition needs one embedding call per
scenario — measured at 1 to 4 items each — so a 384-scenario edition fits in one day's quota only if
nothing else uses the key. Earlier editions, the integration test and the probes did use it, and the
quota was gone after 188 published scenarios. Every subsequent scenario would spend four 90-second
waits and then fail, so the publication was stopped rather than allowed to burn the window and the
quota.

This is the third distinct external limit this edition has met, and the record should be plain about
what each one was: CoArena's 10 requests/minute per key (solved by four keys with one clock each and a
retry ladder that outlasts a minute), the model occasionally answering with a document the edition
cannot use (solved by classifying it as a schema attempt), and now Gemini's 1,000 requests/day on the
free tier, which no amount of pacing fixes. The suite resumes when that quota resets; a paid embedding
key would remove the limit but is not something this run may assume.

The publication is scheduled to resume on its own: a transient timer probes the embedding endpoint
every fifteen minutes, publishes the remaining scenarios once it answers, clears and re-attempts any
cell that produced no decision (bounded at three passes), and then commits, scores and reports. If the
commitment is ever refused the chain stops there and writes why, rather than scoring an edition it
could not commit. Anyone reading this before those steps finish is reading a run in progress.

**At the time of writing the P suite has no verdict.** `v5` holds 188 published scenarios, 6 cells
without a decision and re-attemptable, no commitment, and no sealed byte read. When it completes it must still satisfy the
same conjunction, including zero false admissions. A run that is still going is not a gate that passed,
and neither is a run that has been stopped three times for three different reasons.

## Two engineering findings closed in this edition

**Real embeddings, verified end to end.** Gemini Embedding 2 is integrated into the engine host and the
worker retrieval path
([`gemini_embedder.py`](../../src/custom_memory_engine/integrations/gemini_embedder.py), `CME_EMBEDDING_PROVIDER=gemini`).
Requests are issued at `outputDimensionality = 1024`, the width of the engine's `halfvec(1024)` slot;
every response is checked for count, width and unit norm; retries use tenacity and honour
`Retry-After`; usage is metered; the ONNX default is unchanged. The verification that matters is not a
unit test: a real 1024-dimension Gemini vector written into a real `halfvec(1024)` column is returned by
an HNSW cosine index scan, with the paraphrase ranked first and a strictly smaller distance than the
unrelated sentence — the recorded run printed 0.152 against 0.772 — and every returned vector checked
for width 1024 and unit norm (`test_a_paraphrase_consistently_finds_the_stored_sentence_through_hnsw`).
27 unit controls cover ordering, malformed vectors, retry minimums, bounded backoff, terminal refusals,
width-without-slot, and that an unset provider keeps the previous ONNX and lexical defaults
([`tests/test_gemini_embedder.py`](../../tests/test_gemini_embedder.py)). `verify_deploy_artifacts.py
--require-systemd` passes with 44 `CME_*` variables.

**A-014 closed.** `audit_event` clock-allocation receipts are now indexed by a partial B-tree
`audit_event (user_id) WHERE event_type = 'clock_allocated'`
([`038_clock_audit_index.sql`](../../src/custom_memory_engine/schema/038_clock_audit_index.sql)). Before,
a tenant-scoped allocation read scanned the table and removed 16,384 rows; after, `EXPLAIN ANALYZE`
shows a bitmap index scan returning 64 rows. The rollback restores catalog version
37 and the index is reapplied cleanly
(`test_clock_index_rollback_restores_previous_catalog_and_preserves_receipts`), and the allocator's two
audit reads are pinned to the index (`test_allocator_uses_the_clock_index_for_both_tenant_scoped_audit_reads`).

## Operational record

- **One interruption, no lost cell.** The first U launch was terminated externally at 18:58:40 with 394
  cells predicted. The 394 retained their traces and were not re-run; the six in flight produced no
  decision and were re-attempted after the per-cell option journal was moved aside (see below). The
  resume wrote to a **new** trace scope, so each of the 504 principals has exactly one trace file: 394 in
  the first scope, 105 in the second, and the five re-attempted cells in a fourth. A third scope was
  reserved by the re-attempt that hit the journal collision described next and holds no trace.
- **A resume hazard worth recording.** A cell's option journal is opened `O_EXCL`, so a launch killed
  mid-cell strands that cell until the partial journal is moved. Five cells hit this
  (`FileExistsError`); the partial journals, their digests and their timestamps are preserved in
  `abandoned-journals` in the run directory with an index naming each cell. The re-attempt is the
  design's permitted case — a cell re-attempted only while it has produced no decision.
- **Provider limit request.** The self-service request for 300 requests/minute
  (`lrq_4LsMOm5V5Agkp0sE0I9r9mvY`) is still `pending`, `decided_at = null`, as recorded in the retained
  limits response. Nothing in either edition assumes it; the four-credential envelope works inside the
  published per-key allowance instead.
- **Refusals are counted, not hidden.** At the time of the recorded snapshot the key's own usage record
  reported 56 rate refusals across the day's traffic while this run's transport paced at its signed
  minimum; every one was a retry, and every retried post is a separately reserved ledger row.

## Limitations

The preregistration's six limitations stand unchanged: AI-role custody rather than independent humans;
publisher-retained traces and an unsigned audit; free-tier embeddings priced at a declared reference
tariff rather than an invoice; one model on one provider, at temperature 0, not generalising; provider
identity checked rather than assumed; and a generator gold-position cue in Suite P's public data.
This edition adds four:

7. **Credential rotation is transport, not a variable.** It changes how many requests per minute this run
   may issue and therefore its wall time. It does not change the model, the sampling parameters, the
   prompts or the procedures, and it says nothing about provider behaviour under load beyond the
   per-key refusals recorded above.
8. **Suite U is provider-free.** Its verdict is about the engine's persistence, adaptation and
   attribution machinery on real PostgreSQL. It is not evidence about `gpt-6-luna` or Gemini.
9. **A cached response cannot settle.** The transport refuses a chat answer whose reported prompt usage
   is zero, because that describes a cache hit rather than a billed request, and a physical attempt is
   charged before it is sent. A response that is refused this way costs a charged retry. No such refusal
   occurred in the 38 settled posts of the v3 measurement.
10. **The P edition is unfinished.** No number in this record may be read as its result, and neither
    of its two abandoned predecessors is a result either.
11. **A shared refusal is not a per-key refusal.** Four credentials that are individually within their
    allowance can still refuse together when the run is tuned to sit at the aggregate ceiling. The
    lesson is recorded because the first replacement edition failed three of nineteen cells before the
    ladder and the utilisation were fixed, and a reader should not have to rediscover it from a ledger.

## Reproduction

From `core/memory-engine`, with `PYTHONPATH="$PWD/src:$PWD"` and a disposable PostgreSQL named
`CME_TEST_DATABASE_URL`:

```bash
W5_SUITES=U .venv/bin/python -m evaluation.pilot.w5_confirmatory commit /tmp/w5-run/final
W5_SUITES=U .venv/bin/python -m evaluation.pilot.w5_confirmatory score  /tmp/w5-run/final
W5_SUITES=U .venv/bin/python -m evaluation.pilot.w5_confirmatory report /tmp/w5-run/final
```

The scorer refuses a prediction grid whose digest, package, partitions or generation record changed
after commitment, and it writes the audit and the scores only once. The U commitment names revision
`a0c7f0d`; the provider plan it binds predates `chat_credential_count`, so `commit` and `score` must be
re-run at that revision, not at a later one.

| SHA-256 over original bytes | Digest |
| --- | --- |
| U generation record | `f819963399de6add7092bf453e355220516ebd95a29b08b38ffda262b22b876c` |
| U public partition | `67b3faa5ffd4b04bb9e596b0f065a9d74e04ac31cf08b051a43510c140598ad0` |
| U sealed partition | `f7a1605b721a3820679f47a479d5b7bb4ea0c7652d9dc3f7a1348a5dba7edf01` |
| U package manifest | `06d555e60f4820e49cda35a30abd671a30c1d2e5f1a20c7d80d9553fa8e71eae` |
| U prediction grid (committed) | `b92eeff19e49d26d782944209d64de763c75100081aa0aef890543889e08f91c` |
| P v5 public partition | `01a1e8de248f00ada165afe302b2081cc03057a3006a2c5732343873611cdcb4` |
| P v5 provider plan | `d28e84cc40ed26bc…` (interval 10 s, four credentials, four attempts) |
| Retained evidence: U summary | `reports/w5/confirmatory_v3_u.json.gz` |
| Retained evidence: P throughput arithmetic | `reports/w5/g5_throughput_blocker.json.gz` |
| Retained evidence: the 429 ladder that stopped v4 | `reports/w5/g5_credential_refusal_ladder.json.gz` |
| Retained evidence: the re-attempted cells | `reports/w5/g5_abandoned_cell_ledgers.json.gz` |
| Retained evidence: the embedding quota refusal | `reports/w5/g5_embedding_quota_exhausted.json.gz` |

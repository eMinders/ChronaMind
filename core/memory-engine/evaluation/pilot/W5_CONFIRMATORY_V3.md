# W5 confirmatory edition v3 — preregistered design

**Written before the final editions were generated, before any provider request for them, and before
any sealed partition was read.** Nothing below may be edited after a suite's prediction commitment;
later observations belong in the results report. Deviations are appended with a date, never merging
into the sections they amend.

**Authority.** `V2-D134`. **Superseding note:** an earlier 120-scenario draft of this document was
abandoned before any commitment; see *Recorded deviation 1*.

## What this edition tests

The two frozen G5/G5b editions ran against `cme-local-tls-v1`: deterministic rule-based extraction,
passage classification and embedding. They measured the engine's verification machinery, not an
external model. This edition repeats the design with real external providers.

| Role | Provider | Model | Endpoint |
| --- | --- | --- | --- |
| Proposal, free-form comparator, passage scoring | CoArena | `gpt-6-luna` | `https://coarena.ai/api/v1/chat/completions` |
| Discovery similarity | Google Generative Language API | `gemini-embedding-2` | `https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-2:batchEmbedContents` |

Sampling parameters are identical for both arms of a pair: `temperature = 0`, `seed = 20261204`,
`max_tokens = 1024`, `response_format = {"type": "json_object"}`, one candidate. Embeddings use
`outputDimensionality = 1024` — the width of the engine's `halfvec(1024)` slot — and every response is
checked for count, width and unit norm.

**What differs between the arms is the whole admission procedure, not only the wording.** Both arms
receive byte-identical discovery passages. `P` then runs the engine's candidate generation, statistical
verification, render and refutation path, and reports the tier and confidence the engine actually
computed. `X-freeform` asks the model for a rule and admits any non-empty answer at `tier="verified"`
with confidence and coverage fixed at 1.0, then runs the same scenario probe. The paired contrast
therefore measures two procedures. Any report of this edition must attribute the difference to the
procedures jointly and must not call it a prompt ablation.

## Sample size — why 384 and not 1,024 or 120

The G5 candidate-ratio condition is `far_limit(affected, admitting, total) <= 0.05` with
`evaluation/pilot/w5_design_rehearsal.py::far_limit`:

```
lower = 1 - cp_upper(total - admitting, total, 0.0125)
far   = min(1, 4 * cp_upper(affected, total, 0.0125) / lower)
```

With zero affected scenarios and every scenario admitting, this reduces to
`4 * (0.0125 ** (-1/total) - 1)`. That expression is `14.88 %` at 120 scenarios and `4.59 %` at 384; it
first clears `5 %` at **353**. A 120-scenario edition therefore had **zero attainable probability** of
satisfying the G5 conjunction even under perfect data, whatever the providers returned. That is why
120 was abandoned before any commitment.

`N = 384` is the smallest round count with margin over the 353 threshold and matches the frozen
`own_P_prospective_v2` enrollment, so the two editions are comparable in size. It tolerates **no**
false admission: one affected scenario gives `6.88 %`, above the ceiling. The report will state this
explicitly rather than describing the count as a power compromise.

The scenario is the independence unit. Cells are drawn independently with replacement from the 4 × 2
register × noise grid. The sign-flip null treats paired arm differences as exchangeable within a
scenario; that is the frozen gate's assumption, justified here because both arms read identical
passages, the same model, the same sampling parameters and the same seed, and differ only in the
procedure applied to them. It is an assumption, not a finding, and is reported as such.

## Execution

- Discovery passages: 2 for a clean scenario without a distractor, 4 when a distractor witness pair is
  present. `clean` draws include a distractor with probability 0.75; `noisy_distractor` always does.
  The realized mix is reported with the results, because the per-scenario chat-call count varies with
  it (a full schedule is 1 embedding + 3 proposals + 12 scores + 3 comparator calls = 19).
- Follow-ups: 40 support passages, 136 held passages, 10 controls per follow-up, 3 proposal groups.
- Budget: 40 logical calls, 81,920 reserved input tokens, 40,960 reserved output tokens, **per arm model
  instance**. A scenario builds one instance per arm, so the effective per-scenario ceiling is twice
  that. Every *physical* attempt is charged before it is transmitted; a retry is a new charge and a new
  ledger reservation.
- Retry structure: up to 4 transport attempts per logical call (429/5xx, honouring `Retry-After`,
  capped at 90 s) and, for a structurally invalid document, up to 4 schema attempts, each of which may
  itself use the transport retries. The prompt is never repaired between schema attempts.
- Pacing: at least 6.2 s between request starts per endpoint, from one clock **inside one operating
  system process**. It bounds this run's own traffic to the provider's 10 requests per minute; it is not
  a claim about any other client using the same key.
- A scenario that exhausts its retries is recorded `failed` and is never replaced. A cell is
  re-attempted only while it has produced no decision.
- Suite U: 24 users × 3 noise regimes × 7 arms on real PostgreSQL, zero provider calls. Change turns are
  four of the 39 transitions, drawn independently per user.

## Commitment and scoring

Per suite, and independently:

1. The decision grid is assembled in signed order and hashed.
2. `predictions-<suite>.json.gz` is written, then `commitment-<suite>.json` is created with `O_EXCL`,
   binding the suite, edition, package digest, public and sealed digests, generation digest, provider
   plan digest, source revision, grid digest and row count.
3. Only afterwards does the scorer read that suite's sealed partition, and it passes only that suite's
   committed bytes to `w5_sealed_scorer._score`.

The decision rule is unchanged from the frozen editions: `statistical_success` requires every conjunctive
condition. No condition, threshold or denominator is redefined, and the scorer is not modified.

## Known limitations, stated in advance

1. **Participants are AI agent processes, not independent humans.** Publisher and scorer are separate
   processes with separate databases and separate credentials inside one administrative domain and one
   operator session. `V2-D134` records that the Project Owner accepts this provenance for W5 closure. It
   is not independent multi-person custody and must never be described as such.
2. **Observer traces are publisher-retained.** Receipt effects derive from bytes written before the
   commitment, which the scorer cannot alter afterwards. They are not captured from an independent
   network vantage point, and this edition uses the internal audit path rather than the enrolled
   custodian database, so the audit is unsigned (`observer_allowed_signers_sha256 = 0`).
3. **Embeddings are free tier.** Token counts are the provider's own; the dollar figure is a declared
   reference tariff, not an invoice. Chat prices are published catalogue rates, also not invoices.
4. **One model, one provider.** All conclusions are about `gpt-6-luna` at temperature 0 through CoArena.
   They do not generalise to other models, other providers or other sampling settings.
5. **Provider identity is checked, not assumed.** Every chat response must echo the requested model and
   carry a unique `x-request-id`; a duplicate or missing receipt fails the call.
6. **Generator gold-position cue.** The P generator places a planted-rule witness first in discovery for
   every scenario. The publisher reads the whole public scenario at once, so this is not a sealed-label
   leak, but it is a regularity in the public data and is recorded here rather than corrected silently
   after the fact.

## Recorded deviations

1. **2026-12-04 — 120-scenario draft abandoned.** An earlier draft of this document specified 120
   scenarios. Two scenarios of that edition were published to a disposable engine database and consumed
   real provider calls before the `far_limit` arithmetic above was checked; the edition reached no
   commitment, no sealed partition was read, and none of its decisions are used here. The working
   directory is retained unmodified at `/tmp/w5-run/p120` as an abandoned-attempt record. The final
   editions in this document are freshly generated with new seeds.
2. **2026-12-04 — provider rate limit.** The key is limited to 10 requests per minute. A self-service
   request for 300 per minute is `pending` review and is not assumed anywhere in this design.
3. **2026-12-04 — the P publication is superseded by a multi-credential transport.** The first P
   launch of this edition published **one** scenario of 384 (`p0000`) before it was stopped; it reached
   no commitment, and its sealed partition was never read. At the key's 10 requests per minute one
   scenario costs 19 physical requests (16 chat for the `P` arm, 3 for `X-freeform`, 1 embedding) and
   the observed wall time was 153 s, so the edition needed 16.3 h against the runner's own 10 h window
   and could not have closed even with perfect data. The results report carries the measured arithmetic.
   The Project Owner then supplied four additional credentials for the same provider and model.

   The transport now rotates a fixed, signalled set of chat credentials round-robin **per physical
   attempt**, keeps one spacing clock per credential (so the 6.2 s minimum applies to each key
   separately and no key is ever asked for more than its allowance), records only the credential
   ordinal in the ledger, and refuses a repeated credential or one that also serves the embedding
   endpoint. The per-key allowance was measured before use: eight consecutive posts on one key
   succeeded and the ninth returned HTTP 429, while four keys interleaved returned HTTP 200 with
   distinct `x-request-id` receipts and the pinned model echoed.

   What did **not** change: provider, model, sampling parameters, prompts, the admission procedures,
   the sample size of 384, the fixture and schedule, the gate arithmetic, and the decision rule.
   What changed: the number of paced credential calendars, which the frozen provider plan now records
   as `chat_credential_count = 4`. Because that value is inside the plan digest, the P suite is
   regenerated as **`own_P_prospective_v4`** in a fresh directory with fresh seeds and a new
   generation record. Suite U is unaffected: it makes zero provider calls, keeps edition
   `own_U_prospective_v2` generated under the v3 plan, and was committed and scored under that plan
   before this change.
4. **2026-12-04 — the v4 envelope ran at its ceiling and is superseded.** The v4 edition published 16
   scenarios and recorded **3 failed**. The ledger of one of them shows why, and it is not a model
   failure: a `score` call received HTTP 429 on **four consecutive attempts, each on a different
   credential**, with `Retry-After` of 4, 3 and 2 seconds. Those values were shorter than this
   transport's own backoff, so the four-attempt ladder was spent in nine seconds against a
   per-minute bucket, and the call raised `provider_http_error`. A failed cell is permanent, so an
   edition that fails cells at that rate can never commit.

   Two defects produced it. First, the run sat at ~97% of each key's allowance (6.2 s ≈ 9.7
   requests/minute per key, four keys ≈ 39/minute), so the buckets were emptied by construction and
   every key tipped at the same time — rotation does not help when all credentials are saturated
   simultaneously. Second, `Retry-After` **shortened** the exponential backoff instead of only
   bounding it below, which removed the very waiting that refills a per-minute bucket.

   Both are fixed. `Retry-After` is now a floor: the delay is the larger of the provider's advice and
   this transport's own backoff, so the ladder spans 10 + 20 + 40 = 70 s and covers a full minute
   window. The per-credential spacing is 10 s, after measuring that four credentials sustain 40
   requests/minute with **zero** refusals: that is 6/minute per key and ~24/minute in aggregate — 60%
   of the measured ceiling, so the run no longer depends on sitting exactly at a limit. Provider,
   model, sampling, prompts, procedures, the 384 scenarios, the gate arithmetic and the decision rule
   are unchanged. The P suite is regenerated as **`own_P_prospective_v5`**. Suites U is untouched.
5. **2026-12-04 — a settled answer that cannot be used now costs a schema attempt.** The v5 publication
   stopped after 2 of 18 published scenarios had failed (`p0005`, `p0010`) with a bare `ValueError`.
   The ledgers localise it: **every** posted request settled, no call was left unreconciled, and no
   ledger held more than two schema violations — so neither the transport nor the schema budget
   expired. The failure was raised *after* settlement, in the code that inspects an accepted answer: a
   response whose `finish_reason` was not `stop`, or that carried no single completion, still killed
   the cell outright, because those two checks sat outside the bounded schema retry. A truncated
   document is a structurally invalid document, which the design already bounds at four attempts, so
   this was a classification defect rather than a protocol decision. Both checks now cost a schema
   attempt and are recorded as `document_violation` with their code and no document; four unusable
   answers in a row still fail the call. `ask` still raises the same `ValueError` subclasses, so any
   caller that reads it directly sees what it saw before.

   The two failed cells produced no decision, so the edition's own rule permits a re-attempt; their
   partial ledgers are moved aside and retained with their digests (`abandoned-ledgers` in the run
   directory). The cohort, seeds, prompts, procedures, sample size and gate arithmetic of
   `own_P_prospective_v5` are unchanged, and its earlier cells stand: what changed is how an unusable
   answer is classified, not what the edition measures. The prediction commitment records the revision
   at which publishing finished, so the two pre-fix cells and the rest of the edition are published
   under different code revisions and the same frozen plan; this note is the record of that.

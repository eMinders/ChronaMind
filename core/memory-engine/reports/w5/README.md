# W5 research evidence

The [research specialist](../../../../.claude/agents/chronamind-research.md) maintains the AI-led studies. Its first investigations measured [G5 sample-size sensitivity and PostgreSQL controls](ai_g5_study.md) and [G5b stale form choices across synthetic schedules](ai_decision_clock.md). The [PostgreSQL follow-up](ai_pg_stale_v1.md) compares both policies on all three noise regimes for two prespecified users and records the accuracy loss under violation noise. Each record identifies the population, measurements, limitations and reproduction command.

## Confirmatory edition v3

The [confirmatory v3 record](confirmatory_v3.md) reports what a repeat of both suites on real providers actually established, and what it did not. Suite U passed its 11-condition G5b conjunction again on a fresh 24-user cohort with a change schedule drawing four of 39 transitions per user, committed over 34,272 rows before the sealed read, with no failed cell and no external provider call. Suite P produced no verdict: its 384-scenario edition needed 19 physical requests and 153 seconds per scenario against a 10 requests/minute key, so 7,296 requests inside an 11.24 hour pacing floor and a 16.32 hour measured wall time exceeded the runner's own 10 hour window, which admits 235 scenarios. A four-credential replacement rotates one spacing clock per key: its first attempt, v4, stopped after three of nineteen cells failed when a 429 rotated across all four credentials, because `Retry-After` shortened the backoff and the run sat at 97% of each key's allowance. The v5 edition puts a floor under the backoff and paces at 60% of the measured ceiling. That edition reached 188 of 384 scenarios before Gemini's free-tier limit of 1,000 embedding requests per day was exhausted, and it resumes when the quota resets. G5 stays unproven until an edition commits, scores and clears the conjunction, including zero false admissions. The same record closes A-014 and documents real Gemini Embedding 2 retrieval at the engine's own `halfvec(1024)` width.

## Confirmatory edition v8 — G5 met

The [v8 record](confirmatory_v8.md) reports the edition that decides G5: 384 scenarios published from one
revision (`a272ee6`), a commitment over 6,912 prediction rows and 768 bound traces taken before the
sealed read, and **all twelve conjunctive conditions true** (`undefined = []`, `adverse = []`).
`paired_precision +0.5235` (95% CI `[0.5018, 0.5447]`, 328+/0−/41 ties, F3 Holm `S9 = 5.0e-5`) and
`candidate_far 0/384` with ratio upper `0.048667 <= 0.05`. The FAR margin is thin by construction: one
false admission gives `0.070775` and fails, and the bound first clears `0.05` at 353 scenarios, so 384
carries only a small margin.

What this does **not** carry — and the closure now records it as an owner decision rather than an open question:

- **Gate G-TS is not satisfied** for either deciding edition and cannot be satisfied retroactively: `V2-D42` requires a
  signed `PilotFreeze` at a git tag *before* the run. What exists instead is a retrospective partition-integrity and
  coverage attestation ([`deciding_editions/`](../../evaluation/pilot/deciding_editions/)) that carries
  `gts_gate_satisfied: false`. For G5b it is `cited_only`: U v2's partition bytes were deleted in cleanup, and a
  same-name later generation (`95eb07da…`) was never scored — the digest, not the name, identifies the edition.
- **The observer is unsigned** for v8 (`observer_allowed_signers_sha256 = 0000…0000`, runner called `_score` directly).
- **Independent eligibility sign-off did not occur.** Under `V2-D135` the owner amended that criterion for internal
  closure and records the evidence as **non-independent**; the strict `w5_release_package` path stays unsatisfied and
  unclaimed.

The owner decisions that resolve these are in [`W5_OWNER_DECISIONS.md`](../../evaluation/pilot/W5_OWNER_DECISIONS.md)
(OD-1 G5, OD-2 G5b, OD-3 eligibility/#343, OD-4 custody, OD-5 W6 readiness), signed with three AI-delegated identities
whose public keys and verification transcript are committed.

The [v7 record](confirmatory_v7.md) is kept because it is the edition that scored **adverse** and because
it names the defect that caused it: 14 scenarios were flagged as false admissions and every one admitted
the gold relation with a capital letter. The classifier compared raw strings, so it measured sentence
case. The comparison now folds case, whitespace and a trailing full stop only; because that fix was
motivated by seeing v7's result, it is judged by a fresh prospective edition and v7 stands as adverse.

## Confirmatory edition v6

The [v6 record](confirmatory_v6.md) reports a clean Suite P edition published from one frozen revision
(`52db2a1`) after three abandoned attempts, and it holds **no verdict**. The edition reached 270 of 384
cells. Its blocker is capacity: the only available completion endpoint advertises 300 requests/minute
and admits one or two at a time, measured at 5.1 accepted calls per minute uncontended, 7 of 20 at
four-way concurrency and 2 of 24 at eight-way, with refusals returning immediately and a constant
`x-ratelimit-remaining-tokens` header. A 384-scenario edition needs roughly 8,400 calls, which that
endpoint serves in 30 to 45 hours. Three defects were found and fixed on the way, none of them
methodological: the rubric's `outside_context` state contradicted its own schema, one malformed span
discarded a whole scenario, and an abstention could not name its cause. Measured effect of the second
fix: scenario loss fell from 13.6% to 1.5%. The record also documents two provider properties a reader
is entitled to know — the relay returns different documents for identical requests despite
`temperature: 0`, and it bills ~3,440 prompt tokens per call that the frozen plan does not describe.

The [tracker audit and W6 readiness](w5_tracker_audit_and_w6_readiness.md) verifies the gate matrix's
claims against the repository (`scripts/audit_w5_tracker.py`): **35 of 36** cited paths resolve, all 14
cited tests exist, three published numbers re-derive from their evidence, and no premature completion
phrasing appears. The one unresolved path is the release package the record itself reports as lost.
W6 is **ready to start** (OD-5). The kickoff itself remains a separate Project Owner decision, which `../../PLAN/V2/APPROVAL.md` requires.

## Adaptive preference follow-up

The [paired PostgreSQL experiment](ai_pg_paired.md) compares three policy versions under fixed schedules. The [behavioral stress study](preference_conflict_stress.md) isolates conflicts, missing observations, and identical actions with two possible intentions. The [language study](feedback_language_v1.md) tests grounded defaults and dated exceptions, including PostgreSQL persistence. The [live comparison](preference_live_dev.md) records the provider refusals separately. The [seven-arm assessment](internal_g5b_v1.md) links its frozen protocol, prediction commitment, scores and development observer limitations.

The [real-provider follow-up](live_preference_followup.md) reports exact model identities, paired language judgements, source-grounded changes, stale and conflicting PostgreSQL states, latency and preserved provider failures. It includes both the new direct Luna studies and the adverse behavioral-only comparison.

On fresh English, Spanish and French histories, the contextual worker recognized four of five changes immediately, compared with three for the previous worker. It eliminated three conflicting states. One HTTP 429 left two stale decisions, and end-to-end p95 increased from 8.41 to 13.63 seconds. The archive reproduces all 30 ordinary decision snapshots. [Paired worker comparison](contextual_preference.md)

On the ordinary FastAPI chat path, the first profile abstained in all twelve decisions. The compact `literal-v2` profile correctly stored all nine choices on a fresh three-language cohort, including three switches and three temporary exceptions. Both studies retained every source episode and made no extra model calls on whole-history replay. [Chat studies and offline reproduction](contextual_preference.md#ordinary-chat-first-prospective-edition)

## Development metering provenance

`dev_feasibility_live_llm.json` summarizes the historical development run. The `.example` endpoint and the provider and tariff labels in the three `dev_*.json` files are publication aliases. The export records token usage and the numeric reference rates used to price it. The statement reconciles 102 unique request receipts with the export for a total of $1.4469400 at those rates. An externally issued invoice would be needed to verify an actual charge.

Commit `788af852ad21f7aee4ad9e084525735609304ca0` updated the SHA-256 references for the redacted export and statement. The summary's `export_sha256` and `feasibility.export_sha256` identify the export bytes. Its `provider_statement_sha256`, the export's field of the same name, and `feasibility.budget.reconciliation.statement_sha256` identify the statement bytes. Each set of digests verifies against the files in its own revision.

For the pre-redaction source, use `e2fb17221108117e18714dcb9221270f21671cda`. The following command verifies either source file locally without printing its contents. Run it from the repository root and substitute `dev_provider_statement.json` to check the statement.

```bash
git show e2fb17221108117e18714dcb9221270f21671cda:core/memory-engine/reports/w5/dev_metering_export.json | sha256sum
```

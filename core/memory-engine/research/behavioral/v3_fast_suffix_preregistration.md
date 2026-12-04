# v3 public cognition bounded comparison

## Status

Preregistered before candidate scoring. Edition `v3-fast-suffix-2026-11-30`, revision `research-behavioral-1`.

## Question

Can a public cognition policy reduce time to a supported categorical decision while preserving behavioral accuracy and a conservative abstention rule relative to the frozen `u-public-v3` durable policy?

## Scope

This is a synthetic, behavioral-only comparison of the public cognition decision path. It does not change `u-public-v3`, any frozen configuration, semantic extraction, provider wiring, live-study files, protected splits, or release records. Inputs are invented categorical observations with optional missing observations. Values are selected from the public facet vocabulary `blue`, `amber`, and `green`.

The comparison uses the same chronological observation prefixes for both policies. The candidate is scored only after its implementation and version are fixed. Prefix-paired cases include sequences that are identical through the first two observations and diverge at the third, so the candidate cannot be credited for information unavailable at its decision point.

## Policies

- Baseline `u-public-v3` uses the existing `propose_durable_facet` policy. It examines the last three grounded observations, requires a strict majority, and applies its existing posterior threshold.
- Candidate `v3-fast-suffix-v1` examines the last two grounded observations. It returns a value only when both observations are present, distinct, in-scope observations for the requested slot, and agree. It abstains otherwise. The candidate's output is a proposal only and must still pass the public engine's existing `infer` admission path.

## Fixed population

The corpus contains 12 invented sequences. It includes stable sequences, one-observation noise, missing observations, alternating observations, a change point, and six prefix-paired cases. The complete sequence roster and seed are in `v3_fast_suffix_comparison.py`. No sequence is generated after inspecting scored outcomes.

## Metrics and decision rule

At each prefix of length two through the end, record the returned value or abstention. A prediction is correct when it equals the sequence's declared latent value for that prefix. A prediction is incorrect when it differs. Abstentions are counted separately. Decision latency is the number of observations from the declared regime start through the first correct prediction that remains correct on the next available grounded observation. Cases without such a prediction have missing latency and remain in the denominator for accuracy and abstention.

The candidate is retained as a behavioral improvement only if all three conditions hold on the fixed roster.

1. Accuracy is at least the frozen baseline accuracy.
2. Median decision latency is no greater than the baseline median among cases with a measured latency.
3. Abstention rate is no more than 0.15 above baseline.

All adverse cases, including any candidate-only incorrect predictions, are retained in the result file. No stopping rule, cherry-picking, or post-hoc sequence removal is allowed.

## Public-engine check

The candidate is evaluated through the public `Engine.call` contract in a separate test. When `CME_TEST_DATABASE_URL` names a disposable PostgreSQL database, the test ingests synthetic episodes through `ingest_episode`, reads them through `get`, submits the candidate proposal through `infer`, and verifies the resulting public receipt. Missing database configuration records a skipped integration check and does not alter the synthetic comparison result.

## Resource bound

The comparison performs no provider calls and uses at most 12 sequences × 8 prefixes × 2 policies = 192 pure policy decisions. The PostgreSQL check uses at most 16 synthetic public calls and one disposable tenant. It is not a release or prospective study.

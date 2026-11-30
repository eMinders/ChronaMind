# own_P confirmatory claim package

**Status:** Technical draft. The confirmatory split is unused. This document does not authorize a run and is not a signed PilotFreeze.

## Claim
On the frozen `own_P` confirmatory split, a semantically proposing cognition pipeline has higher precision at verified admission than `X-freeform`, while satisfying the pre-declared false-admission and refutability requirements.

The claim is evaluated at the scenario cluster level. A scenario is the independent resampling unit. Individual turns and probes are nested observations and do not increase the independent sample size.

## Systems

- `P` is the W5 cognition pipeline under evaluation.
- `X-freeform` is the provider-neutral free-form reflection baseline.
- Deterministic co-occurrence, temporal-window, scope-conditioned, and procedure-similarity operators are recall arms. They cannot be substituted for the semantic proposer required by `V2-D92`.
- All systems use the same frozen model, tokenizer, prompt, budget, temperature, adapter, and execution configuration for the declared comparison.

## Estimand and hypothesis

For each scenario, compute the proportion of threshold-qualified verified abstractions whose predicate matches the planted latent rule. The primary estimand is the paired scenario-level difference in `precision@verified` between `P` and `X-freeform`.

- Null hypothesis: the paired mean difference is less than or equal to zero.
- Alternative hypothesis: the paired mean difference is positive.
- The decision uses the pre-registered cluster bootstrap and Holm-adjusted family specified by the canonical statistics plan.
- Results are reported separately by linguistic register and noise level. No pooled result may conceal a failed stratum.

## Required validity criteria

1. The system must preserve the public API boundary and tenant scope.
2. Proposals must be generated without latent rules, sealed metadata, gold predicates, or confirmatory labels.
3. Evidence scoring must be blind to outcome labels.
4. The engine must distinguish provisional hypotheses from threshold-qualified `verify` admissions.
5. `FAR_tau` is computed only over threshold-qualified verification opportunities with its denominator stated.
6. The refutation path must attempt counter-evidence and record recovery or retirement.
7. The result must include finite-sample bounds, dependence treatment, multiplicity adjustment, missingness, exclusions, and all negative controls.
8. The report must retain the candidate-conditioned FAR as **undefined** if no candidate crosses the verification threshold. It must never be represented as zero percent.

## Frozen data contract

The source split is `research/benchmarks/splits/own_P.yaml`. Its dev/test split file hash and dataset manifest hashes are recorded in `research/benchmarks/splits/FREEZE_LIST.md` and `research/benchmarks/own_P/MANIFEST.txt`. The test bytes are protected by G-TS and the `PilotFreeze` authorization guard.

The confirmatory run must record the exact git tag, config execution hash, split-file hash, dataset hash, model and tokenizer identifiers, prompt hash, seed, budget ledger, adapter version, and artifact hashes before scoring. It must create the one-shot claim before the first test-split read. A crash or partial run permanently consumes the claim.

## Statistical protocol

- Scenario is the cluster and resampling unit.
- Bootstrap intervals and paired comparisons use the declared finite-sample procedure in `evaluation/stats`.
- Holm adjustment covers the pre-declared confirmatory family. No post-hoc family expansion is allowed.
- Threshold qualification is evaluated through `verify`, with the CP bound gating verification rather than candidate creation as resolved by `V2-D40`.
- Undetermined observations remain in conservative bounds.
- Exclusion rules are applied before outcome inspection and recorded with reasons.
- No result is called supported when the applicable bound, denominator, or validity control is undefined.

## G4 limitation carried forward

The W4 development null suite produced zero threshold-qualified false admissions. Its scenario-level one-sided 97.5% Clopper–Pearson upper bound was `0.0362166926`. The candidate-conditioned false-admission bound was undefined because zero candidates crossed the verification threshold. The confirmatory report must preserve those two denominators separately and predeclare how a zero candidate denominator affects interpretation.

## Approval state

This draft is ready for methodology review. It is not approved or frozen. The missing external actions are a completed development-only RL-100 pilot record, a J7 testing-matrix review, three genuine distinct sign-offs for `methodology_owner`, `project_lead`, and `supervisor`, a committed/tagged `PilotFreeze` envelope, and the one-shot claim created immediately before any authorized confirmatory run.

# Hidden-state preference comparison

## Status

Frozen before candidate scoring on 2026-12-04 as edition `v3-state-filter-2026-12-04`, revision `research-behavioral-1`.

## Question

Can a fixed finite-state filter handle intermittent preference violations, durable changes, and missing observations with fewer wrong or stale decisions than the frozen public `u-public-v3` policy while retaining a measurable decision delay?

## Scope and evidence

This is a provider-free, behavior-only simulation over invented categorical observations. The baseline is the existing public `propose_durable_facet` implementation in `src/chronamind_cognition/facets.py`, exercised through its normal pure function entry point. No frozen v1, v2, or v3 implementation or configuration is modified. No historical efficacy result, protected split, live study, deployment record, or private data is used. The result is a research measurement and carries no release authority.

A decision is scheduled after every prefix of at least two opportunities. Each policy receives the same ordered observations and sees neither the latent state, the case label, the generator seed, nor the scoring metadata. A missing observation is represented by `None` and remains in the chronological input. A present observation can be an intermittent violation of the latent preference.

## Frozen generative design

The generator uses `random.Random(20261204)`, all seven public `context_2` values in `SLOTS` order, 24 opportunities per case, and 32 cases in each of four strata. The total is 128 cases and 2,944 scheduled decisions per policy.

- `stable_noise` keeps one latent value throughout, with missing probability `0.10` and violation probability `0.20`.
- `durable_change` changes once at opportunity 12 and remains changed, with missing probability `0.10` and violation probability `0.10`.
- `intermittent_change` changes at each opportunity with probability `0.08`, choosing a different value uniformly, with missing probability `0.10` and violation probability `0.12`.
- `hidden_gap` consists of 16 pairs. In each pair one member keeps its starting preference and the other changes at opportunity 12. Both have missing observations at opportunities 10 through 14, with missing probability `0.10` elsewhere and violation probability `0.10`. Swap the old and new labels on the changed member's visible path starting at 12. From opportunity 12 until the first present observation (exclusive), the twins have identical observable histories and different truth. Score both members in this interval as `paired_gap`. Score all remaining decisions as `other`. This partition isolates a deliberately indistinguishable prefix. Outside that interval, noisy choices can still support multiple explanations. All opportunity numbers are one-based.

Initial values are uniform. A violation chooses one of the other values uniformly. The generator records the latent path and the visible path before any policy is evaluated. No generated case is removed after observing a score.

## Frozen policies

`u-public-v3` calls `propose_durable_facet` with its existing behavior.

`v3-state-filter-v1` is a research-only Bayesian filter. Before each present observation it applies a transition model with persistence `0.92`, then applies an emission model with reliability `0.88`. Missing observations receive no emission update but still pass through the transition model. The policy emits the highest-posterior value only when at least two present observations have been seen and its posterior is at least `0.90`. Ties abstain. These parameters are fixed before scoring and are not fitted to the generated outcomes. The filter is evaluated as a pure proposal and is not wired into the public API.

The forward recursion follows Rabiner's treatment of latent states, transition probabilities and observation probabilities. Our persistence, reliability and decision threshold are assumptions about invented preferences. [Rabiner, Proceedings of the IEEE (1989), §III.A](https://doi.org/10.1109/5.18626)

The filter explicitly abstains when the posterior does not identify one value at the threshold. A hidden-gap interval remains a separate scoring path, so abstention cannot remove those decisions from the unconditional denominator.

## Measures

All scheduled decisions remain in the denominator. Record `correct`, `wrong`, `stale`, and `abstain`. `stale` is a subset of wrong predictions where the emitted value occurred in an earlier latent regime. Report unconditional accuracy, wrong rate, stale rate, abstention rate, emitted accuracy, and the complete count denominator. Report the same measures separately for `other` and `paired_gap` decisions. Also report each generator stratum and split decisions by whether their last three opportunities contain a missing observation.

For every latent regime change, record the first correct prediction on a grounded opportunity confirmed by the next grounded opportunity in the same regime. Report delay in opportunities from regime onset, the median among confirmed transitions, and the number of censored transitions. A terminal or fully unobserved transition remains censored. No correct prediction is confirmed against itself.

The candidate is described as a measurable simulated improvement only if its unconditional correct count is at least the baseline's, its unconditional wrong and stale counts are each no greater, its confirmed-transition median delay is no greater when both medians are defined, and it does not increase the censored-transition count. The report still retains adverse strata and all decision-level counts. These criteria do not convert the simulation into a deployment decision.

## Controls

Tests verify that both policies receive missing opportunities, that the filter cannot emit from one observation, that a hidden-gap decision is included in the paired-gap denominator, that stale errors are a subset of wrong errors, and that a terminal change cannot confirm against itself. The generated roster is deterministic and its size, strata, and design digest are pinned.

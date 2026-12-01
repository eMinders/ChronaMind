# W5 design sensitivity and toy rehearsal

**Decision for review: the proposed counts alone do not establish feasibility.** The [unsigned design](W5_PROSPECTIVE_PROTOCOL.md) proposes 1,024 scenarios and 256 users. The calculations below use hypothetical baseline distributions. No confirmatory sample, estimated provider price, or measured baseline distribution enters them.

From the engine directory, run `python -m evaluation.pilot.w5_design_rehearsal` in the engine Python environment. The [script](w5_design_rehearsal.py) emits the complete grids and rehearsal results as JSON on stdout and creates no study artifacts. Two local executions produced identical stdout, SHA-256 `b67ad10b85c023af138dfca716bd1ea6937c14e579907f2d09690858924a2e3e` (Python 3.12 environment, NumPy 2.5.5, SciPy 1.18.1). Existing [CP](../stats/clopper_pearson.py), [paired sign-flip](../stats/permutation.py) and [Holm](../stats/multiplicity.py) arithmetic runs directly on invented numbers. The registered bootstrap model currently accepts other named datasets and endpoints. A W5 cluster adapter and a synthetic equivalence check are needed to connect it to these suites.

## What the counts can resolve

Assume independent clusters. For a comparator success probability `b`, P probability `p=b+d`, and within-pair arm correlation `r`, the paired binary variance is `v=p(1-p)+b(1-b)-2r sqrt(p(1-p)b(1-b))`. Approximate positive-direction power at a two-sided cutoff by `Phi(d/SE-z[1-alpha/2])`. The local 80% detectable effect is `(z[1-alpha/2]+z[.80])*SE` at the stated variance. These normal approximations assess single contrasts. The sign-flip, bootstrap, control and safety conjunction can reduce overall gate power.

| Sensitivity case | Result |
|---|---|
| S9, `.08` absolute gain, baseline `.50`, within-pair correlation `.40` | With 20%, 50%, 80% jointly admitting, plan on 204, 512, 819 defined pairs (round down). Approximate powers are .317, .774, .949 at `.05/5`. Corresponding local 80% detectable gains are .130, .082, .065. This models one binary precision observation per arm per defined scenario. Actual precision can be fractional and admission can select a different population. |
| S9 baseline and dependence | At 50% joint admission and baseline `.80`, power is .826 with independent arm scores and .973 with correlation `.40`. For the same yield and baseline `.50`, independent arm scores give .500. Marginal admission rates alone cannot identify joint yield. At 80% P and 60% baseline admission the joint range is 40–60%, with 48% under independence. At 48%, only-P is 32%, only-baseline 12% and neither 8%. |
| Candidate FAR, 1,024 scenarios | At 205 P-admitting scenarios, even zero affected scenarios gives upper .09884. At 512, bounds for zero and one affected are .03677 and .05352. At 819, four affected gives .05700. At 1,024, four gives .04409. These use the proposed candidate cap of four and the two scenario binomial limits in the proposal. |
| F4, baseline `.40`, gain `.05` | Each component uses 60 binary opportunities per user (20 in each noise condition), within-pair arm correlation `.30`, and exchangeable intraclass correlation of paired differences across those 60 opportunities. `SE=sqrt(v*(1+59*ICC)/(60*256))`. At ICC `.05`, `.30`, `.70`, approximate powers at `.05/6` are .997, .427, .157. Local 80% detectable gains are .033, .071, .107. At ICC `.30`, gain `.02`, power is .049. Different recommendation/support baselines can be read separately from the full grid. |
| UM4 margin `.02` | With true increase zero and all 256 users contributing paired rates, approximate probability that the upper limit clears the margin is 1.000, .893 or .359 for paired-user SD .05, .10 or .20. Zero exposure in either required condition makes its denominator undefined. |
| Missing execution | Independent per-cluster loss `.001` gives complete-grid probability `.999^1024=.359` for G5 and `.999^256=.774` for G5b. Loss `.01` reduces these to .000034 and .0763. Common outages violate the independence assumption. A completed zero-admission scenario remains observed. An incomplete required output blocks support. |

S14 and S15 each require two comparisons. With unknown component dependence, the probability that all four pass cannot exceed the weakest component's power at the relevant cutoffs. The displayed `.05/6` is the conservative first F4 step. A joint gate-power estimate requires eligible development estimates of the four effect distributions and their correlations, admission dependence, dissent opportunity and stale-action frequency. No sample-size recommendation follows without those assumptions and a prespecified minimum scientifically relevant gain.

## Ordered toy execution and observed controls

Twelve invented integer identifiers are paired across six toy arms. P uses a public parity cue, generic/static/freeform choose a fixed action, and asserted-only additionally abstains on selected recommendation/support slots. Gold is constructed only when the scorer is called after the immutable prediction tuple has been hashed. Each scenario has one toy qualified prediction per arm. Support checks membership of the one required precedent. Replayed budgets use 20 scheduled choices per user. This is an ordering and arithmetic rehearsal within one Python process. Its claim lives in memory. The toy has no custody isolation, durable lock, semantic admission pipeline, provider calls or real scheduler.

| Exercised behavior | Observed result |
|---|---|
| First use and interruption | Event order was claim → prediction commitment → scorer received gold. A second call to the same session refused with `consumed`. An injected interruption left only the claim event and refused retry. Removing one prediction refused with `incomplete_or_duplicate_grid`. |
| Generic fallback and paired scoring | Generic choice scored .50 on real toy choices. Precision and form-choice gains were +.50. Recommendation and support gains were +.667 and +.750. The adjusted p-values were .15625 (S9), .15625 (S14), .046875 (S15). FAR upper bound was 1.0 with 12 admitting scenarios and zero false predictions. Both conjunctive gates lack support on these rows. |
| UM4 whole-user bootstrap | With four personalizing actions per noise condition and user, 10,000 PCG64 whole-user resamples gave [0, 0] on clean traces. Injecting one stale action at (c) for six of twelve users gave [.0625, .1875], failing the proposed .02 margin. |
| Dissent and exposure controls | Seven-cycle P trace stayed clear. The toy no-sticky arm recurred at cycle four. Suppressing recurrence in the control failed the contrast. Utilities at exposure caps 0, 5, 10 were .50, .625, .75. Flipping the scorer gold reversed the precision gain to −.50 and lowered those utilities to .50, .375, .25. The flip tests scorer direction only. The required runtime refute/recover/retire sequence remains untested here. |

## Physical-call and token envelope for approval

Proposed hard ceilings per execution unit are 32 physical provider attempts per scenario-arm and 96 per user/noise/arm-budget trace. Every proposal, verification, embedding, setup, auxiliary inference and failed physical attempt charged to the study consumes the same envelope. No execution-time budget expansion. Proposed per-attempt ceilings are 4,096 input and 512 output tokens, inclusive of provider-accounted overhead and reasoning tokens. Local deterministic processing uses zero provider tokens. Providers unable to enforce or account for these ceilings require a revised pre-creation budget.

| Work | Units | Maximum attempts |
|---|---:|---:|
| G5, two arms | 1,024 × 2 | 65,536 |
| G5b, P at three budgets plus generic, static, asserted-only and no-sticky | 256 × 3 noise conditions × 7 traces | 516,096 |
| Total | 7,424 | 581,632 |

The ceiling is **2,382,364,672 input tokens and 297,795,584 output tokens**. At a sustained 120 completed attempts/minute, using the full call ceiling would take about 81 hours before other work. Monetary ceiling at flat per-million-token prices `I`, `O` is `2382.364672 I + 297.795584 O` plus any separately billed operations. No provider price, call mix, achievable throughput or ability to fit the work under these caps was measured.

## Evidence still needed before release

- A representative development-only end-to-end run through the semantic proposer, verified-admission, null/refutation and seven-cycle dissent paths. Record all arms' admission cells, paired variance, individual and joint baseline distributions, stale-action denominators, coverage of noise levels, frontier slopes and diversity. Verify UM4 and whole-user intervals through the actual scoring adapter, including zero-denominator and cap-exhaustion behavior. Attach traceable call counts, token usage, latency, retention settings, actual rate limits and a priced budget. Revisit fixed counts and caps before creation if the sensitivity is unacceptable.
- The implementing team must demonstrate the real suite-scoped entry point, edition routing, durable shared-root claim, no replay after process death or concurrency, independent scorer and sealed release ordering on artificial inputs. Exercise all arms, the complete grid, abstention, no admissions, missing labels, stale harm, paired bootstrap, and counter-world recovery. Bind exact revisions and invocations to the review package.
- The Project Owner, independent custodian and three freeze roles still need to complete the distinct creation, eligibility, freeze and execution steps in the [release checklist](W5_PROSPECTIVE_PROTOCOL.md). This development evidence supplies none of their decisions.

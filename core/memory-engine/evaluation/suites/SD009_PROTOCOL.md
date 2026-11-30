# SD-009 sparse-user calibration protocol

SD-009 is an evaluation-only protocol for users with three to ten recurring observations. It composes the W4-C hierarchical facet posterior with the W4-B admission predicate.

## Evidence paths

Behavioural observations are latent-process samples. They use the hierarchical posterior for a provisional estimate. They become `verified` only when the existing admission predicate passes its one-sided CP bound, coverage threshold, refutation-attempt requirement, and negative-control requirement. The verified result retains `tau_confidence = 0.90`, `tau_coverage = 0.60`, and an explicit CP-bound requirement.

An assert-written single-valued claim is a stated preference. It is self-evidence of the user's stated value and is not counted as repeated samples from a latent process. The result is labelled `stated_preference`, and it does not weaken or alter the behavioural CP rule.

Every provisional result reports `provisional_precision`, using the hierarchical posterior mean. The label therefore carries a measurable precision estimate rather than an unmeasured promise. Provisional values remain outside verified-only rendering and recommendation paths when consumed by later evaluation work.

## Frozen assumptions

- The hierarchical pooling window is 90 complete days.
- The dissent window is `K = 7` cycles.
- The deployment thresholds are `tau_confidence = 0.90` and `tau_coverage = 0.60`.
- The calibration data are deterministic dev-only data. The confirmatory split is never read by this instrument.

The dev report demonstrates the 3, 5, 7, and 10 observation cases plus a three-observation stated-preference case. It records tier, evidence kind, posterior precision, confidence lower bound, coverage, and whether the CP requirement applied.

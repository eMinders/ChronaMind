# SD-009 sparse-user calibration

This dev-only report uses deterministic synthetic counts. It does not read the confirmatory split.

- Seed: `9207`
- Hierarchical window: `90` days
- Dissent window: `K = 7` cycles
- Frozen thresholds: `tau_confidence = 0.90`, `tau_coverage = 0.60`

| observations | evidence | tier | posterior mean / provisional precision | confidence lower | coverage | CP required |
|---:|---|---|---:|---:|---:|---|
| 3 | latent_process | provisional | 0.861905 / 0.861905 | 0.734712 | 1.000000 | yes |
| 5 | latent_process | provisional | 0.895238 / 0.895238 | 0.834518 | 1.000000 | yes |
| 7 | latent_process | provisional | 0.895238 / 0.895238 | 0.879821 | 1.000000 | yes |
| 10 | latent_process | verified | 0.895238 / 0.895238 | 0.914824 | 1.000000 | yes |
| 3 | stated_preference | verified | 0.850340 / 1.000000 | 1.000000 | 1.000000 | no |

The 3, 5, and 7 observation behavioural cases remain provisional because their CP-bound admission gate does not pass. The 10 observation case is verified only when the ordinary CP bound, coverage, refutation, and negative-control gates pass.

The stated-preference case is an assert-written single-valued claim. It is verified as self-evidence and is labelled separately from latent-process calibration. Its result does not convert behavioural observations into statistical evidence.

- Verified behavioural case retains thresholds and CP requirements: **True**
- Provisional precision is reported: **True**
- Stated fast path is self-evidence: **True**

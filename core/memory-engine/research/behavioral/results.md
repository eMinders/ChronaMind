# Two-witness suffix comparison on public PostgreSQL

Keep `u-public-v3`. On the fixed twelve invented histories the suffix policy lost three correct decisions and prevented two wrong ones. It failed the preregistered correct-count criterion. Neither policy enters a release on this evidence.

| Public form decision | Frozen v3 | Two-witness suffix |
|---|---:|---:|
| Correct / 72 scheduled | 46 (63.9%) | 43 (59.7%) |
| Wrong / 72 | 3 | 1 |
| Stale / 72, included in wrong | 0 | 0 |
| Abstained / 72 | 23 | 28 |
| Correct / emitted | 46/49 | 43/44 |
| Median confirmed latency, observed regimes | 2 interactions | 2 interactions |
| Regimes without confirmation | 10/20 | 10/20 |

The alternating case accounts for both prevented errors and three lost correct decisions. The suffix rule also recovered one additional correct decision in each of the two cases with gaps. The isolated-noise and ambiguous-blue cases each lost a correct decision. The double-noise and lasting-change sequences had identical first four observations. Both policies inferred amber after the fourth observation. That choice was wrong on double-noise and correct on lasting-change.

Edition 2 froze the complete instrument in `6bd6c64`. Predictions were committed in `331f691` before scoring. The earlier invalid run and its scoring defects are recorded in `second_edition.md`. The first PostgreSQL fixture attempt stopped on a public insufficient-evidence refusal with the test clock pinned. The completed run used the existing public personalization fixture's normal advancing clock and recorded engine refusals as abstentions. It made 748 public calls (168 ingests, 393 reads by ID, 93 inferences, 93 form queries and one method registration), with zero inference rejections. No provider calls occurred.

These are repeated, dependent decisions on a fixed finite roster. The experiment exercised the public form-preference path with a new target per decision, separate synthetic tenants and no intervention budget. Accuracy measures modeled latent preference immediately after a prefix. Deployed next-action accuracy and population-level uncertainty are outside the evidence. The raw per-prefix decisions are in `predictions.json`. Apply `score` separately to each arm for the ordered regime latencies and censoring counts.

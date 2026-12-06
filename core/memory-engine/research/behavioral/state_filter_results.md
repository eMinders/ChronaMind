# Latent preference after an observed history

The full-history filter recovered 582 additional correct decisions in 2,944 scheduled opportunities on this synthetic roster. It also made four additional wrong decisions, and stale errors rose from three to nine. The frozen rule requires both error counts to stay at or below v3. The candidate failed that rule. This experiment supports retaining v3 and leaving the candidate in research.

| Measure | Frozen v3 proposal | Full-history filter |
|---|---:|---:|
| Unconditional accuracy | 1,650/2,944 (56.05%) | 2,232/2,944 (75.82%) |
| Wrong | 9 (0.31%) | 13 (0.44%) |
| Stale, included in wrong | 3 (0.10%) | 9 (0.31%) |
| Abstained | 1,285 (43.65%) | 699 (23.74%) |
| Accuracy on emitted values | 1,650/1,659 (99.46%) | 2,232/2,245 (99.42%) |
| Median detection delay among confirmed changes | 3 opportunities | 2 opportunities |
| Changes without confirmation | 19/99 | 14/99 |

For delay, a correct decision on a grounded observation requires another correct prediction at the next grounded observation in the same regime. Delay counts opportunities from onset through the first member of that pair. A missed change stays in the censored count. Histories with more changes contribute more transitions.

| Stratum (736 decisions each) | Correct v3 / filter | Wrong v3 / filter | Stale v3 / filter | Abstained v3 / filter | Median delay v3 / filter | Censored v3 / filter |
|---|---:|---:|---:|---:|---:|---:|
| Stable with violations | 423 / 556 | 5 / 3 | 0 / 0 | 308 / 177 | — | 0 / 0 of 0 |
| One durable change | 483 / 607 | 2 / 5 | 2 / 5 | 251 / 124 | 3 / 2 | 1 / 0 of 32 |
| Intermittent changes | 434 / 564 | 2 / 5 | 1 / 4 | 300 / 167 | 2 / 2 | 17 / 14 of 51 |
| Paired histories with a gap | 310 / 505 | 0 / 0 | 0 / 0 | 426 / 231 | 6 / 5 | 1 / 0 of 16 |

Of the 582 additional correct decisions, 569 came from prefixes with a missing opportunity among the last three. On those 918 decisions v3 always abstained. The candidate made 569 correct predictions, six wrong predictions (five stale) and 343 abstentions. For the other 2,026 prefixes, the gain was 13 correct decisions. The experiment compares two policies that differ in memory length, transition and emission rates, and handling of missing observations. It does not estimate each design choice's separate effect.

The 16 twin pairs supply 96 decisions where the same visible prefix has conflicting gold values. One twin's preference persisted and the other's changed during the gap. Both policies abstained on all 96 decisions, giving zero unconditional accuracy on that subset. Any deterministic behavior-only rule issuing a value on each such prefix could be correct for at most one member per pair. On the remaining 2,848 decisions, v3 and the filter were correct 1,650 and 2,232 times respectively. Missing evidence on the twins defines a separate decision path where further informative observation or an explicit preference statement would be needed to distinguish the twin states.

The endpoint is a proposal about current latent state after a prefix. The 128 invented histories share a fixed generator, with dependent prefixes and paired gap histories. The measured gains depend on simulated persistence, symmetric violations and the missingness process. The study did not measure user preferences, prediction of the next observed action, PostgreSQL admission, or a released intervention. There were no provider calls. The full decision rates and delay counts are in [state_filter_results.json](state_filter_results.json).

Commit `673edde` froze the generator, roster digest, scorer, parameters and controls before scoring. Reproduce from `core/memory-engine` with `uv run --no-sync python -m research.behavioral.state_filter`. Run the four instrument controls with `uv run --no-sync pytest -q research/behavioral/test_state_filter.py`. [Protocol](state_filter_preregistration.md)

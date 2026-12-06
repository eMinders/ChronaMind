# Preference adaptation under conflicting choices

Under the frozen six-form scoring rule, v3 returned **34/48 correct choices**, compared with 31/48 for v2 and 40/48 for v1. V3 personalized 35 forms and v2 personalized 32. Neither used a superseded preference in these scenarios. V1 personalized 45 and used a superseded preference five times. This is a set of constructed contrasts, so the totals describe these cases with equal weight. [Frozen plan](preference_conflict_stress_plan.md)

| Public scenario | Correct forms v1 / v2 / v3 (of 6) | Abstentions v1 / v2 / v3 | Stale actions v1 / v2 / v3 |
|---|---:|---:|---:|
| Stable | 6 / 6 / 6 | 0 / 0 / 0 | 0 / 0 / 0 |
| Single exception | 6 / 4 / 5 | 0 / 2 / 1 | 0 / 0 / 0 |
| Two exceptions | 6 / 3 / 3 | 0 / 2 / 2 | 0 / 0 / 0 |
| Persistent switch | 4 / 5 / 5 | 0 / 1 / 1 | 2 / 0 / 0 |
| Switch and reversion | 4 / 4 / 4 | 0 / 2 / 2 | 2 / 0 / 0 |
| Interleaved conflicts | 4 / 1 / 2 | 2 / 5 / 4 | 0 / 0 / 0 |
| Missing observation | 6 / 4 / 5 | 0 / 2 / 1 | 0 / 0 / 0 |
| Switch after missing observation | 4 / 4 / 4 | 1 / 2 / 2 | 1 / 0 / 0 |

V3 met the prespecified comparison against v2. It improved three cases by one correct choice each and tied on the other five, with equal stale counts in every pair. One isolated exception still cost v3 one form. Two consecutive exceptions produced identical predictions to a genuine two-turn change followed by reversion because their public observations were identical. V3 was wrong to switch in one world and right in the other. A stale count of zero in the exception-only world means the mistaken new choice was never an abandoned preference. Form correctness counts that mistake.

From `core/memory-engine`, run `uv run --no-sync python -m evaluation.pilot.preference_conflict_stress` to emit all 24 rows, including the six chosen actions per row. The runner executes the publisher's three form policies and the cognition facet proposal on public observations. Ingestion and retrieval use in-memory doubles, recommendations and support abstain, and no provider is called. PostgreSQL admission, population prevalence, and the full G5b conjunction require separate evidence.

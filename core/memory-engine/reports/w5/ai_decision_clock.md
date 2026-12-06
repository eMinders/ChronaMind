# AI-led offline G5b decision-clock experiment

The trailing-suffix publisher made **0 stale choices in 640 personalized forms** under seed-dependent preference changes. Its form accuracy still fell from 1,224/1,280 under consistent preferences to 1,170/1,280 under change. The five-turn publisher made 86 stale choices in the same 640 personalized forms. Both used their ten-form budget for every synthetic user.

From `core/memory-engine`, run `.venv/bin/python -m evaluation.pilot.ai_decision_clock` for per-seed counts on stdout. Two executions produced SHA-256 `836739f48d40d7d0fa5078ab19b6951f59bffe1151dc34bcde0b42ec8dd9657c`.

The design fixed consecutive seeds 0–7, eight users per seed, the consistent and change conditions, both publisher versions at P-10 and v2 at P-0 before collecting outcomes. Every draw was retained. The generator sampled four switch turns per change user. Of 256 switches, 119 first became visible before scored forms began, 125 first became visible at a scored form and 12 arrived after the final form choice. The current turn is ingested after its choices. Each arm saw the same ordered public events for each user and seed. The synthetic labels were parsed for scoring after all predictions for that seed.

| Seed | v1 stale / personalized | v2 stale / personalized | v1 forms correct / scheduled | v2 forms correct / scheduled |
| --- | ---: | ---: | ---: | ---: |
| 0 | 8/80 | 0/80 | 145/160 | 149/160 |
| 1 | 6/80 | 0/80 | 147/160 | 147/160 |
| 2 | 14/80 | 0/80 | 139/160 | 145/160 |
| 3 | 10/80 | 0/80 | 143/160 | 147/160 |
| 4 | 11/80 | 0/80 | 142/160 | 143/160 |
| 5 | 14/80 | 0/80 | 139/160 | 147/160 |
| 6 | 10/80 | 0/80 | 143/160 | 147/160 |
| 7 | 13/80 | 0/80 | 140/160 | 145/160 |

Both P-10 policies had 0/640 stale forms under consistent preferences. The change-minus-consistent differences were +13.44 percentage points for v1 and 0 for v2. Equal exposure counts per user make these pooled differences equal to the means of the paired user differences. At P-0 the stale rate was undefined (0/0) for all 64 users in each condition. The generic fallback answered 584/1,280 forms correctly in each condition.

The experiment runs `generate_u_edition`, `run_condition_arm` and `score_user_trace`. A controlled in-memory inference function reads only the publisher's supplied, already ingested observations and returns their majority, breaking ties by first observation. V2 can abstain after a contradiction and spend its budget later, when generic forms can be correct. Recommendation and support always abstain, and the correction probe is disabled. Thus the personalizing-action denominator consists entirely of forms. Runtime admission, PostgreSQL behavior, the violation condition, model error and the full G5b conjunction are outside this experiment. These descriptive counts are synthetic engineering evidence. External study performance and independent replication remain unmeasured.

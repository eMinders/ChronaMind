# Preference conflict stress study v1

Frozen at base `d2c4d5c` before collecting outcomes. This synthetic diagnostic asks which decisions cost accuracy after an apparent contradiction. The PostgreSQL comparison on generated users measures broader runtime behavior. This diagnostic isolates the ambiguity in a sequence of choices with no explicit statement of intent.

Use one invented public archive and the same actions through turn 18 on every trajectory. Each row below specifies observations on zero-based turns 19–24. `B`, `A`, `T` denote blue, amber, and teal. `?` denotes an uninterpretable context-2 action. Prior observations are all blue. The six scored forms occur on turns 20–25, before ingesting that turn's observation. Each form's desired action is the durable preference after the preceding observation. A temporary exception has a different observed action but leaves that preference intact. Every scored form is preference-sensitive. The generic silver fallback counts as incorrect. The P-10 cap cannot bind across these six choices.

| Case | Public observations | Durable preference after each observation |
|---|---|---|
| Stable | BBBBBB | BBBBBB |
| Single exception | BABBBB | BBBBBB |
| Two exceptions | BAABBB | BBBBBB |
| Persistent switch | BAAAAA | BAAAAA |
| Switch and reversion | BAABBB | BAABBB |
| Interleaved conflicts | BATBAB | BBBBBB |
| Missing observation | B?BBBB | BBBBBB |
| Switch after missing observation | B?AAAA | BBAAAA |

Compare the signed U policy implementations v1, v2 and v3 at P-10 through `run_condition_arm` with controlled in-memory public ingestion and inference. For each case and policy report correct forms out of six, abstentions, stale actions and personalized forms. A choice is stale only if it personalizes with a formerly active durable value that has since been abandoned. Always report counts when the denominator is zero. The two `BAABBB` rows intentionally have identical observable input. They must produce identical predictions for each policy although the ground truth differs. This is a control for access to latent intent and tests the limit of what any behavioral or language model can infer from actions alone.

Decision rule: characterize the per-case tradeoffs, with no population claim. Claim a strict improvement over v2 across these scenarios only if v3 has at least as many correct forms and no more stale actions in each case, with a strict improvement in at least one case. Expose each exception to that criterion. Retain all rows and all policies. No provider calls, parameter selection, protected inputs or release decisions. This design is for development only.

# Real-model preference extraction and PostgreSQL replay

Direct CoArena `gpt-6-luna` delivered 31 of 32 scheduled timeline responses with the requested identity. On the 15 turns where both prompts returned an answer, `extract-v4` improved one interpretation of a lasting change and tied on fourteen. A correct extraction did not ensure a correct current memory. Both arms left nine of sixteen ordinary next-opportunity states correct. In four streams neither arm recognized any of the five explicit revisions as a unique current choice grounded in the revision turn. The return to Spanish illustrates the distinction: the previous Spanish claim happened to match the requested reversal because the intervening German preference had never been recorded.

## Availability and denominators

| Prospective development edition | Planned cells | Physical POSTs | Usable exact-identity outputs | Matched semantic result |
|---|---:|---:|---:|---|
| CoArena Ergo, four multilingual timelines | 32 | 32 | 3 | One tie, 15 undefined pairs. All three delivered interpretations correct. 22 HTTP 429 and seven 503. |
| CoArena Ergo, slower submission on four fresh turns | 8 | 8 | 2 | Zero complete pairs. V3 correctly withheld a routine alert method and missed the daily email default. Four 503s and two output-limit truncations. |
| CoArena Ergo with DeepSeek capacity fallback, four new turns | 8 | 14 | 2 | Zero complete pairs. V4 correctly withheld an emergency-only change and missed a lasting audio preference. Six 503s triggered six fallback POSTs. All six returned HTTP 200 identifying `gpt-6-luna` when `deepseek-v4-1-flash-1017` had been requested. Both names were listed separately, without documented alias in the catalog entry. |
| BazaarLink DeepSeek, four timelines | 32 | 3 | 0 | Three consecutive 429s triggered the prespecified stop. All 29 unattempted rows are present. |
| Direct CoArena Luna, four timelines | 32 | 32 | 31 | One v4 win, zero losses, fourteen ties and one undefined pair. One 429. |

Small availability probes precede each provider edition. CoArena listed Ergo and returned 503 followed by 200 on two minimal completions. Its `/embeddings` endpoint returned 404 for the authorized Ergo model. BazaarLink listed its specified model and returned 429 to a minimal completion. A direct request for Luna returned the requested model, complete valid JSON and the expected value. The previous `gpt-6.2-sol` study's sixteen HTTP 402s remain. The historical records identify the response status only; no billing statement establishes the cause. The earlier account’s balance could not be verified from another provider’s response. [Sanitized availability diagnostics](preference_provider_diagnostics.json)

Direct Luna v3/v4 had 15/16 and 16/16 usable responses. The blinded rubric counted 10/15 and 12/16 correct, with four vs three missed defaults. Both arms lost the material workshop qualification on one French preference. The reviewer classified each such extraction as both a false promotion and an unsupported extension. On all 16 dispatches per arm, median/p95 request times in seconds were 3.27/6.39 for v3 and 2.92/7.17 for v4. Provider-reported input/output tokens were 13,527/7,232 and 18,506/6,263. No provider-issued invoice was supplied. Timings mix delivered responses and failures, and order was counterbalanced. Variation across providers, time windows and scenarios prevents a causal attribution to pacing or model family. [Timeline protocol](../../evaluation/pilot/ERGO_PREFERENCE_DEV.md) · [Serial protocol](../../evaluation/pilot/ERGO_PACED_DEV.md) · [Failover protocol](../../evaluation/pilot/ERGO_DELIVERY_DEV.md) · [BazaarLink protocol](../../evaluation/pilot/BAZAAR_PREFERENCE_DEV.md) · [Direct Luna protocol](../../evaluation/pilot/LUNA_PREFERENCE_DEV.md)

## Memory after each turn

Each frozen replay committed an episode through the public engine before admitting model candidates under its tenant role. We inspected the current self-preference across every slot. A wrong retained old value is stale, two incompatible current values are conflicting, and absence is an abstention. These counts describe available memory for an ordinary next opportunity. No assistant consumed the resulting action in this study.

| Condition | Correct | Stale | Conflicting | Absent | New revision grounded immediately |
|---|---:|---:|---:|---:|---:|
| Ergo unassisted, either arm | 2 | 2 | 0 | 12 | 0/5 |
| BazaarLink unassisted, either arm | 0 | 0 | 0 | 16 | 0/5 |
| Luna v3, unassisted or original lexical adjudication | 9 | 5 | 2 | 0 | 0/5 |
| Luna v4, unassisted or original lexical adjudication | 9 | 3 | 4 | 0 | 0/5 |

All five changes in each frozen condition reached the next change or timeline end without a unique grounded revision, so their recognition latencies are censored. Original lexical adjudication received **zero questions** on all 32 Luna cells. Different slot names survived in parallel in Spanish and French, including `notification_channel` and `project_notice_channel`. On the original Ergo replay, the failed request carrying a true change left the old email preference active for two opportunities in both arms. The corpus always retained its dated episodes. This separated service failure, extraction error and persistence failure.

## Replaying the persistence repair

The original lexical run offered no neighbours. At engine revision `87573e5`, the opt-in recall path offered an eligible current speaker preference for the Spanish notification change and the French notes change. Direct Luna judged both relationships to be updates (two physical calls, two HTTP 200 responses, 603 reported input tokens and 191 output tokens). The worker called the judge outside the database transaction. The engine then locked and superseded the exact prior claim, retaining its historical evidence. All sixteen episodes were preserved. No new extraction requests were made.

| Measure across the same 16 v4 turns | Original lexical path | Repaired path |
|---|---:|---:|
| Correct ordinary next-opportunity state | 9 | 13 |
| Stale state | 3 | 3 |
| Conflicting state | 4 | 0 |
| Absent state | 0 | 0 |
| Revision recorded from its own turn | 0/5 | 2/5 |
| Median / p95 write-path wall time, including model time | 38 / 78 ms | 41 / 2,266 ms |

Both recognized changes took zero additional interactions after the speaker stated them. Feedback and both caption changes remained unrecognized through their observation windows. The old Spanish caption still matched the final desired value by coincidence. The two model calls took 2.18 and 2.06 seconds; all other turns required zero calls. This is a post hoc mechanism comparison on exposed synthetic cases, with observed latency on a disposable database. It does not estimate the cost or error rate when a speaker has many eligible prior preferences. The setting is opt-in. [Frozen repair protocol](../../evaluation/pilot/LUNA_PREF_REPAIR.md) · [Original lexical snapshots](luna_lexical_snapshots.json.gz) · [Repaired snapshots and relation receipts](luna_repaired_snapshots.json.gz)

## New language instruction on fresh domains

Direct Luna completed all 16 extraction calls. The masked reviewer scored v4 6/8 and v5 8/8: two gains, six ties, zero losses, and zero false promotions or unsupported claims in either arm. V5 recognized the changed shipping destination for books and paper format for train itineraries. Both prompts retained the work-only qualification on receipts and withheld a new standing preference on the four exception, hypothetical or future-choice turns. Median/p95 latency was 2.88/7.04 seconds for v4 and 3.70/6.63 seconds for v5. Tokens were 9,139 input and 3,809 output for v4 versus 10,555 and 3,684 for v5. One model answer per turn and arm does not estimate cross-day reliability. This evaluation ends at structured extraction. [Frozen transfer design](../../evaluation/pilot/LUNA_PROMPT_TRANSFER.md) · [All responses](luna_transfer_responses.json.gz) · [Masked ratings](luna_transfer_ratings.json)

## Engineering and limitations

The worker now distinguishes a provider refusal from a legitimate empty extraction, dead-letters durable billing failures after one call, and retains bounded backoff on transient failure. Exact reported model identity can be required on the worker. Structured clients refuse output explicitly marked truncated, even when the prefix parses. Prior behavior and the opt-in versions are covered by focused and PostgreSQL controls. The authenticated endpoint, exact returned identity, and reported token totals are separate observations.

Two exposed diagnostic cases showed that the model correctly proposed the new default and resolved an effective-now phrase to a date, but the decoder required a date literal in the quote. The opt-in `extract-v4-anchored` decoder recognizes two narrow English constructions and writes validity at the trusted turn instant. It uses the same v4 prompt. Success on those two source documents is a regression repair. `extract-v5` instead changes the model instruction about source time and qualification; its prospective transfer cases use different domains. [Transfer protocol](../../evaluation/pilot/LUNA_PROMPT_TRANSFER.md) · [Repair comparison](../../evaluation/pilot/LUNA_PREF_REPAIR.md)

The behavioral-only alternative also had a cost. Across 72 next choices, requiring an agreeing two-observation suffix reduced wrong choices from three to one, reduced correct choices from 46 to 43 and increased abstentions from 23 to 28. Both policies had median confirmed latency of two interactions with ten of twenty regimes censored. Frozen `u-public-v3` remains the behavioral policy. The first diagnostic's scoring defects and its corrected edition are recorded together. [Behavioral results](../../research/behavioral/results.md)

All results are AI-led development measurements on authored cases. CoArena and BazaarLink received synthetic text and model requests only. The ratings are arm-masked AI reviews; they supply no human eligibility decision or independent custody. The 11-component internal G5b scorer result, missing independently observed UM8, and fresh-edition G5/G5b release conditions retain their original status. [Release disposition](../closure/75-w5-gates.md#disposition)

## Recorded evidence

Each responses file is gzipped UTF-8 JSON with every scheduled cell. The delivery file includes each physical attempt. The ratings join opaque handles to arms after review. Each PG file contains the input digest, ordered snapshots, source evidence, timing and the state after that turn. The design commits preceded dispatch. The original direct Luna source is `40215cf`. A response refusal, a truncated completion and an unattempted cell all stay outside semantic accuracy denominators.

The state summary can be reproduced offline from the engine directory with `uv run --no-sync python -m evaluation.pilot.luna_state_report reports/w5/luna_pg_snapshots.json.gz`. To inspect the action at a particular turn, the snapshot lists both the active statement and the turn that supplied its evidence. The collector rejects a changed study implementation. For code inspection or a separately authorized rerun, use git revision `dc5c800` for Ergo timelines, `4b18634` for serial, `0f15ccf` for failover, `f4993e2` for BazaarLink, `8e086e9` for Luna timelines and `a70b8ba` for transfer. Existing response ledgers suffice for offline replay. The semantic rating files preserve the reasons for each human-readable verdict.

- [Ergo responses](ergo_live_responses.json.gz) · [Masked ratings](ergo_live_ratings.json) · [PG snapshots](ergo_pg_snapshots.json.gz)
- [Serial responses](ergo_paced_responses.json.gz) · [Masked ratings](ergo_paced_ratings.json)
- [Failover attempts](ergo_delivery_responses.json.gz) · [Masked ratings](ergo_delivery_ratings.json)
- [BazaarLink responses](bazaar_live_responses.json.gz) · [PG snapshots](bazaar_pg_snapshots.json.gz)
- [Luna responses](luna_live_responses.json.gz) · [Masked ratings](luna_live_ratings.json) · [PG snapshots](luna_pg_snapshots.json.gz) · [Original lexical-adjudication snapshots](luna_lexical_snapshots.json.gz)

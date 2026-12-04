# Preference changes through the worker and PostgreSQL

The contextual worker recognized four of five stated changes immediately, compared with three for the previous repaired worker. It made six fewer provider calls and left no conflicting preferences. A rate limit on an English feedback change left the old choice active for two decisions. End-to-end p95 increased. These observations support keeping the contextual worker opt-in. [Prospective protocol](../../evaluation/pilot/CONTEXTUAL_DEV.md) · [Complete study archive](luna_contextual_paired.json.gz)

## Results on the frozen timelines

The 15 ordinary next-opportunity decisions per arm include 13 with a standing preference and two without one. The two appropriate abstentions remain in the total and earn no correct prediction. The unit is a turn in one of three authored histories. Decisions within a history are dependent. No assistant response was generated from the resulting state.

| Measure | Previous repaired worker `b89afd1` | Contextual worker `11be140` |
|---|---:|---:|
| Correct ordinary actions / all scheduled decisions | 10/15 | 11/15 |
| Correct ordinary actions / decisions with a standing choice | 10/13 | 11/13 |
| Personalized actions | 10 | 13 |
| Stale actions / personalized actions | 0/10 | 2/13 |
| Other wrong personalized actions | 0 | 0 |
| Abstentions, including the two decisions with no established preference | 5 | 2 |
| Conflicting / absent / missing snapshots | 3 / 2 / 0 | 0 / 2 / 0 |
| False promotions / turns with an exception or other negative opportunity | 0/8 | 0/8 |
| Supported defaults decoded / turns establishing a default | 8/8 | 7/8 |
| Changes recognized on the stating turn / censored changes | 3/5 / 2 | 4/5 / 1 |
| Exact episodes retained / cumulative prefix checks | 45/45 | 45/45 |
| Completed / requeued jobs | 15 / 0 | 14 / 1 |
| Physical extraction + relation requests | 15 + 6 | 15 + 0 |
| Usable exact-identity outputs / physical requests | 21/21 | 14/15 |
| Provider-reported input / output tokens | 18,871 / 7,679 | 22,701 / 7,060 |
| Extraction latency median / p95, seconds | 3.14 / 7.91 | 5.27 / 13.40 |
| Turn latency median / p95, seconds, excluding artificial pacing | 5.01 / 8.41 | 5.44 / 13.63 |
| Turn latency median / p95, seconds, including pacing | 7.78 / 16.88 | 7.40 / 36.89 |

Both workers recognized the Portuguese-to-Dutch caption change in Spanish and both revisions of French design feedback. The previous worker ended the English feedback stream with two incompatible standing values. The contextual worker missed the switch to a checklist when its extraction request returned HTTP 429. The following trial offered no evidence of a new standing choice, so the old margin-comment preference was stale again. At the final English reversal, a live extraction grounded the current preference in that turn. A match with the original standing value alone would not count as recognition. At a projected event time seven days later, all 15 episodes per arm were readable verbatim, with correct final states in two of three baseline streams and all three candidate streams.

The six baseline relation calls had a median latency of 2.81 seconds. No candidate turn requested a separate relation judgement. Subtracting the measured extraction HTTP duration from each turn’s unpaced wall time gives median/p95 residual time of 198/4,996 ms for baseline and 126/230 ms for candidate. This descriptive residual includes remaining provider, worker and database time. The slowest candidate extraction took 13.40 seconds and was a successful Spanish initial default. With 15 observations per arm, nearest-rank p95 is the slowest turn. The lower residual does not establish a lower end-to-end latency. The candidate also used more input tokens and exposed a wrong accepted action after a provider failure. There is no independent invoice for this study.

A subsequent review found that the single-call worker could apply a valid handle to a claim naming a different slot. The deployed option now checks the normalized slot against the offered slot and checks it again when locking the target. Database controls cover mismatched and matching slots. In an offline inspection of the archived responses, all five non-null candidate targets named the slot originally offered for that handle. The live accuracy and latency above belong to `11be140`, before the safeguard and instruction revision.

The subsequent cooldown repair honors a provider’s retry deadline. In a separate mocked-HTTP test on real PostgreSQL, a nine-second cooldown left the update queued. Once due, the second attempt updated the preference with the original change turn as evidence. Both episodes remained intact. The frozen first-draw study disabled retries, so its two stale actions remain in the comparison. [PostgreSQL recovery control](../../tests/integration/test_provider_cooldown_db.py)

## Reproduction

From `core/memory-engine`, run `uv run --no-sync python -m evaluation.pilot.contextual_archive reports/w5/luna_contextual_paired.json.gz`. The verifier unpacks the exact manifest, 36 physical request records, six worker histories and the stored report in a private temporary directory. It recomputes the frozen scorer offline and checks its result and all 43 input digests against the archived report. The freeze preceded dispatch. The runner used distinct archived packages, separate migrated PostgreSQL databases and the normal worker entry point. All 30 scheduled jobs ran once. The HTTP 429 was retained without a replacement turn or retry. [Frozen roster and scorer](../../evaluation/pilot/contextual_score.py) · [Runner](../../evaluation/pilot/contextual_dev.py)

## Ordinary chat, first prospective edition

The chat application has its own classifier and sends external episodes and grounded assertions over the public Tier B API. On a fresh twelve-turn English, Spanish and French study at `8d2ffbc`, direct Luna served ten exact-identity responses. All ten identified the intended preference slot and scope. The two final French calls returned HTTP 429. Across the twelve decisions the application returned **zero correct standing preferences, twelve abstentions, zero stale or wrong personalized actions and zero false promotions on three temporary exceptions**. It recognized none of the six switches and reversals. All 30 cumulative episode checks and all twelve episode checks on final replay passed. Whole-history replay made zero additional model requests. The frozen offline model fixture had passed all twelve decisions.

Median/p95 provider time was 2.79/5.03 seconds and median/p95 `MemoryEngineClient.add` time was 2.89/5.07 seconds. The ten delivered responses reported 14,311 input and 3,671 output tokens. The public and PostgreSQL snapshots agree. The first instrument retained the slot and scope fields but omitted other decoded fields used by admission, so it cannot identify which check refused each proposed preference. Two unkeyed claims written on the French model failures remained outside standing preferences. This run failed the preregistered acceptance condition.

Extract `luna_chat_capture_first.zip` into an empty directory and run `python3 apps/api/tests/live/preference_score.py /path/to/directory/study-{en,es,fr}.json` from the repository root. The original study is reproducible at `8d2ffbc`. [First protocol](../../../../apps/api/tests/live/CONTEXTUAL_MEMORY_LIVE.md) · [First evidence archive](luna_chat_capture_first.zip)

## Development and release evidence

A separate behavioral filter made 582 more correct predictions over 2,944 simulated opportunities. It also increased stale decisions from three to nine and failed its predeclared selection rule. The existing `u-public-v3` behavioral policy remains selected. The model catalog exposed no named embedding model and a separate authenticated request to the direct Luna `/embeddings` endpoint returned HTTP 404. The development results leave the original G5/G5b enrollment requirements outstanding. [Behavioral result](../../research/behavioral/state_filter_results.md) · [G5 profile check](../../evaluation/pilot/LUNA_G5_READINESS.md) · [Release disposition](../closure/75-w5-gates.md#disposition)

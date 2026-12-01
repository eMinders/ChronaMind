# UM-010 development verification (#332)

| Criterion | Evidence | Observed result and control |
|---|---|---|
| 1. Scoped, typed facets | `tests/integration/test_facet_ledger_db.py::test_all_six_facets_write_only_scoped_hypotheses_with_expiry_and_provenance` | Six configured slot/value pairs produced six inferred abstractions. Each carried two source IDs, its canonical semantic slot and facet, and a finite expiry. A direct protected-attribute request left the count at six. |
| 2. Grounding, bitemporal visibility, and RLS | `tests/integration/test_facet_ledger_db.py::test_grounded_current_distinct_user_turns_supply_the_three_states_and_all_provenance` | Five distinct user turns yielded three support, one counter, and one undetermined. A false quotation, assistant turn, duplicate turn, other tenant, and read clock preceding the evidence each failed admission. |
| 3. Lifecycle, correction, deletion, and costs | `tests/integration/test_facet_ledger_db.py::test_public_typed_inference_replays_expires_obeys_specific_dissent_and_erases_with_its_source` | The first choice appeared in hypotheses with a confidence bound and the profile’s seven-day expiry. Replay returned the same receipt. Dissent blocked the same choice with fresh sources and admitted another choice. The cost report counted two successes and one refusal with zero model tokens. Deleting a contributing memory removed the changed choice from public reads. |
| 4. Development metrics and recovery | `tests/test_facet_development.py::test_development_scores_are_stable_separate_by_regime_and_use_pre_action_predictions` | On three synthetic 40-turn streams, UM1 was 0.975 for consistent and intermittent noise and 0.925 for a change at turn 12. Revision took two turns. Accuracy at offsets 1, 5, and 20 was 0, 1, and 1. Three of 38 interventions used a stale choice. Post-switch F1 was 26/28, and the evolving frontier ended at 38 interventions with utility 0.875. |
| 5. Public-only evaluator input | `tests/test_facet_development.py::test_public_replay_refuses_label_bearing_envelopes_and_out_of_order_observations` | An extra expected-action field, a duplicate event, and a non-increasing turn index were refused. The first public observation yielded no prediction and the second matching choice yielded one. |

## Public own_U development replay

The full default development release contains 20 users with 24 turns each. PostgreSQL replay used all 480 public event texts, timestamps, event IDs and session IDs. The test ingested each public turn, then called `infer_facet` with only source IDs seen so far. All 406 inference receipts returned form-only hypotheses with at least two readable source artifacts in public `provenance`. Before each turn, the replay selected the previous inferred choice for that context or used a generic fallback. This is a development form-choice simulation. The evaluator scored the completed trace using the existing `recover_latent_user(public_events)` reference solver. Only scenario ID and noise level were used for grouping. [Replay test](../../tests/integration/test_own_u_public_facet_replay_db.py) · [Evaluator](../../evaluation/user_model/public_replay_scores.py)

| Noise | Users | UM1 precision / recall / F1 | UM2 first revision / correct revision (turns) | UM3 accuracy at +1 / +5 | UM4 stale actions / interventions | UM10 final interventions per user / utility |
|---|---:|---|---|---|---|---|
| Consistent | 7 | .7639 / .7222 / .7347 | 8 / 8 | 0 / 0 | 21 / 126 (16.67%) | 18 / .6250 |
| Inconsistent | 7 | .7639 / .6389 / .6847 | 8 / 11 | 0 / 0 | 21 / 112 (18.75%) | 16 / .5417 |
| Evolving | 6 | .7639 / .7222 / .7347 | 8 / 8 | 0 / 0 | 18 / 108 (16.67%) | 18 / .6250 |

The public reference identifies a change in one preference at turn 10 in every regime. In the inconsistent group, the first revision was an abstention. Across all groups, the first inferred choice matching the new value arrived after the +5 checkpoint. The final observed turn is 23, so the +20 checkpoint at turn 30 is unavailable. UM9 requires a wholesale regime switch, which this release does not provide. Each UM10 point averages exposure and cumulative scheduled-choice accuracy across users in the same regime at the same prefix length. The recorded output includes the complete 25-point frontier for each regime, including the empty prefix. [Recorded results](332-own-u-dev.json)

A paired method family received an explicit Tier-C dissent at turn 9, outside the main scoring arm. All 20 users blocked immediate re-inference under a new idempotency key. Across subsequent opportunities and the immediate retries, the engine refused 60 attempts to rederive the rejected value and admitted 33 inferences of the changed value. Every user recovered. This probe measures responses to an injected correction in the live development stream.

Reproduce with `pytest -q tests/integration/test_own_u_public_facet_replay_db.py` from the engine workspace against a disposable PostgreSQL database. The test checks the reported metrics and every frontier point against the committed development results.

## Synthetic control

Reproduce per-turn scores and the full frontier from the engine workspace with `PYTHONPATH=src:. python -m evaluation.user_model.facet_development`. The fixtures use public own_U event shapes and a closed vocabulary of decision-relevant choices. These are development measurements. G5b and held-out claims require separate evidence.

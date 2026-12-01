# C-020 development verification (#326)

| Criterion | Evidence | Observed result and control |
|---|---|---|
| 1. Grounded sources, scope, method and typed candidate | `tests/integration/test_cognition_candidates_db.py::test_public_discovery_scores_only_grounded_claims_visible_to_the_principal` | Production PostgreSQL wiring returned the three Alice claim IDs and their readable turn reference. Adding a Bob claim left the candidate and `(3, 0, 0)` counts unchanged. |
| 2. Semantic and deterministic recall | `tests/test_cognition_candidates.py::test_proposals_preserve_multilingual_evidence_and_distinguish_each_recall_arm` | Two semantic components and four individually identified deterministic groups. English, Arabic and paraphrased passages shared a relation. Reversing input order yielded an identical result. |
| 3. Blind scoring and split isolation | `tests/test_cognition_candidates.py::test_each_blind_call_contains_only_the_proposed_relation_and_one_readable_passage` | Six scoring calls each received one passage and its predicate. Foreign content, an opaque reference, inferred content, scope and source identifiers were absent from the wire capture. The run used synthetic inputs. |
| 4. Safe abstention | `tests/test_cognition_candidates.py::test_a_provider_failure_discards_the_entire_attempt` | Four failures covering malformed proposals, model unavailability, ungrounded quotation and invalid score returned zero candidates. A separate malformed-vector control recorded zero provider calls. |
| 5. Role and channel isolation | `tests/test_cognition_candidates.py::test_a_tier_c_context_is_refused_before_the_provider_sees_anything` | Tier C was refused before the first provider call. The implementation makes read-only public queries and returns provisional candidates with evidence. |

`tests/integration/test_cognition_pipeline_db.py::test_public_discovery_submits_an_inference_only_when_the_turns_ground_the_relation` exercises the complete production write with a synthetic provider. English inverted phrasing, Arabic clauses in Arabic frames, and English clauses in an Arabic frame each produced an inferred hypothesis with two supports out of two opportunities. An indirect statement suppressed the same write despite the provider labeling both passages as support. The source language therefore remains inspectable at the engine ledger boundary.

The development provider and embedder are deterministic fixtures. These checks establish the candidate contract and isolation. Live-model recall and held-out precision require separate measurement.

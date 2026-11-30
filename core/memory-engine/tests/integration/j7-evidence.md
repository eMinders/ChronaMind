# J7 evidence manifest

**Audit revision:** `51072c67980f8a06b9dfa273f60385dbfbbca655`

| ID | Command | Commit | Result | Limitation |
|---|---|---|---|---|
| E-01 | `python3 validation/mechanical_checks.py Graduation_Project_Proposal.md Methodology_and_Consistency_Checklist.md CHANGELOG.md` | 51072c6 | PASS, all hard checks | Advisory phrasing review hits remain. |
| E-02 | `diff validation/cp_bounds.output.txt <(python3 validation/cp_bounds.py)` | 51072c6 | PASS | Reference script verification only. |
| E-03 | `docker ... psql -f validation/bitemporal_checks.sql` | 51072c6 | PASS, 43 assertions | Reduced schema. |
| E-04 | `CME_TEST_DATABASE_URL=postgresql://... pytest -q tests/test_predicates.py evaluation/stats/tests/test_{bootstrap,permutation,multiplicity,clopper_pearson,decisions}.py tests/integration/{archival/test_t1_to_t5,test_predicates_db,test_full_schema,test_transactions_db,test_rls_isolation,test_tenant_integrity_db,test_retrieval_deletion_db,test_leak_scanner_db,test_audit_content_db,test_clock_queue_db,test_queue_regressions_db,test_replay_gate_db,test_concurrency_and_hnsw,test_slow_lane_concurrency_db}.py` | 51072c6 | PASS, 525 passed, 0 skipped, 52.89s | Disposable local PostgreSQL. The RL-093 fixture is synthetic. |
| E-05 | `CME_TEST_DATABASE_URL=postgresql://... pytest -q tests/test_clock.py tests/integration/{test_lifecycle_transitions,test_deletion_suite_db,test_deletion_through_cognition_db}.py` | 51072c6 | PASS, 89 passed, 0 skipped, 25.78s | Dev deletion suites only. |
| E-06 | `pytest -q tests/test_protocols.py::test_stable_session_sort_and_tie_increment` | 51072c6 | PASS, 1 passed | Pure unit case. |
| E-07 | `pytest -q -k 'shipped_judge_floor or host_embeds_the_question or unrelated_question_is_still_unanswered or judge_refuses_the_near_miss or floor_is_swept or fusion_beats_the_alternatives or dense_arm_moves_paraphrases'` | 51072c6 | 7 skipped | Every skip was reproduced and named in the report. Missing local bge-m3 and bge-reranker-v2-m3 assets. |
| E-08 | GitHub Actions run `46443862908`, `custom-memory-engine.yaml`, verify job | 51072c6 | PASS, 5,095 passed, 7 skipped, 204.42s | CI environment used prepared assets and disposable PostgreSQL. The summary gives no per-skip names. |
| E-09 | GitHub Actions default-install job from the same run | 51072c6 | PASS, 3,498 passed, 1,588 skipped | Deliberately excludes optional vendor/model packages. It is not the J7 integration total. |
| E-10 | `CME_TEST_DATABASE_URL=postgresql://... pytest -q tests/integration/test_full_schema.py::test_invariant_1_rejects_archived_row_without_evidence_or_derivation tests/integration/test_full_schema.py::test_invariant_1_accepts_source_deleted_tombstone_through_deletion_transition` | 3b5a62f | PASS, 2 tests | Legal archival and deletion transitions exercise ordinary archived rejection and explicit source_deleted exemption. |
| E-11 | `test_slow_lane_concurrency_db.py::test_eight_slow_lane_workers_commit_one_temporal_claim_per_turn` plus `test_concurrency_and_hnsw.py` | 33d092f | PASS, mandatory LOAD-CONC and descriptive HNSW evidence | Eight slow-path workers cover two users and same-user contention. Synthetic HNSW study remains descriptive. |

## CI skip reconciliation

The verify job's seven skips are the following model-asset cases, reproduced locally at E-07.

- `tests/test_hybrid.py::test_shipped_judge_floor_is_inside_uncensored_asset_extremes`
- `tests/integration/test_host_e2e_db.py::test_the_host_embeds_the_question_so_a_paraphrase_is_found_over_http`
- `tests/integration/test_host_e2e_db.py::test_an_unrelated_question_is_still_unanswered_with_an_embedder_configured`
- `tests/integration/test_host_e2e_db.py::test_the_judge_refuses_the_near_miss_the_dense_arm_alone_would_have_answered`
- `tests/integration/test_retrieval_eval_db.py::test_the_floor_is_swept_and_the_constant_matches_the_measured_operating_point`
- `tests/integration/test_retrieval_eval_db.py::test_the_fusion_beats_the_alternatives_and_keeps_its_place`
- `tests/integration/test_retrieval_quality_db.py::test_the_dense_arm_moves_paraphrases_and_cross_script_questions`

The seven cases require pinned local embedding or reranker assets. Their skips do not establish a pass for the model-dependent checks. The default-install total has a different, intentionally broader skip set and is reported separately.

## Review boundary

This manifest records commands, commit, result and limitations. It does not sign J7, read confirmatory split contents, implement W5, or authorize pilot work.

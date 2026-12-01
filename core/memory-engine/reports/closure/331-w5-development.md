# C-026 development verification (#331)

| Criterion | Public-entry evidence | Result and control |
|---|---|---|
| 1. Grounded counter-evidence and authority | `tests/integration/test_refutation_workflow_db.py::test_each_counter_must_be_readable_grounded_in_scope_and_current` | A Tier-B caller retired its inferred belief using a readable grounded citation. Missing, foreign, out-of-scope, future, inferred, mismatched-hash and fabricated-span evidence were refused. A mixed request wrote zero audit or association rows. Tier C was refused. |
| 2. Recovery and lifecycle | `tests/integration/test_refutation_workflow_db.py::test_recovery_preserves_the_revision_and_replays_the_original_receipt` | A later same-lineage refinement remained inferred while its predecessor retired. One audit row named the revision, method, reason and linked evidence count. Attempt count advanced from three to four. With no eligible refinement, the audit reports retirement. |
| 3. Idempotency and erasure | `tests/integration/test_refutation_workflow_db.py::test_recovery_preserves_the_revision_and_replays_the_original_receipt` | Exact retry returned the original timestamped receipt. A different request against the retired target was refused. Deleting the cited counterexample removed its association and left the retired belief retired. |
| 4. Concurrency with deletion | `tests/integration/test_scheduled_deletion_fence_db.py::test_deletion_and_prepared_write_serialize_in_both_commit_orders` | Both transaction orders exercised a real waiting PostgreSQL lock. A queued refutation bearing an obsolete deletion epoch was refused. A refutation that held the fence first completed before deletion. |

The targeted integrated run covered the watcher, refutation and queued deletion fence together. All 16 cases passed on disposable PostgreSQL after integrating association-specific provenance and the queued deletion watermark. The input was synthetic.

# C-025 development verification (#338)

| Criterion | Evidence | Observed result and control |
|---|---|---|
| Public association validation and role isolation | `tests/integration/test_contradiction_watcher_db.py::test_watcher_receipts` | Four PostgreSQL scenarios exercised a fresh inference, grounded claim, Tier-B-origin association and protected attribute. The outcomes were refutation, confirmation, refusal and refusal respectively. Another principal received no notice. |
| No false retirement on changed evidence | `tests/integration/test_contradiction_watcher_db.py::test_watcher_receipts` | An injected `contradiction_changed` refusal left the target inferred, produced zero refutation notices and left the notification eligible for retry. A valid replay then retired it and wrote one audit event. A further notification produced no additional action. |
| Scheduler dispatch | `tests/integration/test_cognition_pipeline_db.py::test_development_notification_refutes_the_inference_through_the_scheduler` | A public notification passed through the production scheduler, consulted the association and used its grounded endpoint to retire the targeted inference. |
| Budget | `tests/test_contradiction_watcher.py::test_zero_does_not_open_stream` | A zero budget made zero engine calls and consumed no stream entries. Two duplicate receipts consumed two budgeted opportunities without unbounded enumeration. |

The watcher checks the link again in the engine write transaction. Its local journal records a refutation only after the public operation returns a retirement receipt for the expected artifact. A stale contradiction requires a separately scheduled verification with fresh evidence.

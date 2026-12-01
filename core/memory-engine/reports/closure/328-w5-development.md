# C-027 development verification (#328)

| Criterion | Evidence | Result and control |
|---|---|---|
| Physical attempts and effect identity | `tests/integration/test_cognition_pipeline_db.py::test_public_discovery_submits_an_inference_only_when_the_turns_ground_the_relation` | The public pipeline accounted for a provider parameter retry and its individual attempts. Injected failures on either side of the PostgreSQL cost commit exercised queue restart and deduplication. The accounting retry preserved the inference effect and original event identities. |
| Redaction, aggregation, retries and isolation | `tests/integration/test_migration_m36_cost_db.py::test_concurrent_replay_reconciles_attempts_effects_and_tenant_windows` | Concurrent submissions of the same attempt produced one insertion. Three recorded events represented one distinct produced version. Known input tokens summed to six. The failed row retained an unknown-usage count. Another principal saw zero rows. A synthetic secret remained absent from serialized rows. |
| Storage bounds and rollback | `tests/integration/test_migration_m36_cost_db.py::test_rollback_guards_nonempty_ledger_and_restores_previous_catalog` | Rollback refused to discard a populated ledger without an explicit discard request. The retention control excluded events aged 31 days and the capacity control bounded rows to the configured limit. |
| Normal facet path | `tests/integration/test_facet_ledger_db.py::test_public_typed_inference_replays_expires_obeys_specific_dissent_and_erases_with_its_source` | The default public cost report counted two successful writes and one refusal. Deterministic local inference recorded zero tokens. |

A crash between PostgreSQL effect commit and local queue completion uses the engine idempotency key on replay. Pending accounting delivery uses durable attempt identities. Measurements use a synthetic provider and disposable PostgreSQL.

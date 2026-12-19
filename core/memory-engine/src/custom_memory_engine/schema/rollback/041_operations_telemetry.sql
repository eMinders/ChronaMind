-- Rollback for migration 41: remove operational telemetry tables and triggers, restoring exact v40 catalog.
DROP TRIGGER trg_deletion_request_journal_delete ON deletion_request;
DROP TRIGGER trg_deletion_request_journal_update ON deletion_request;
DROP TRIGGER trg_deletion_request_journal_insert ON deletion_request;
DROP TRIGGER trg_job_queue_metrics_delete ON job;
DROP TRIGGER trg_job_queue_metrics_update ON job;
DROP TRIGGER trg_job_queue_metrics_insert ON job;
DROP FUNCTION sync_erasure_journal_delete();
DROP FUNCTION sync_erasure_journal_update();
DROP FUNCTION sync_erasure_journal_insert();
DROP FUNCTION sync_queue_metrics_delete();
DROP FUNCTION sync_queue_metrics_update();
DROP FUNCTION sync_queue_metrics_insert();
DROP FUNCTION add_queue_delta(text, text, bigint);
DROP TABLE maintenance_status;
DROP TABLE erasure_journal_status;
DROP TABLE queue_metrics_aggregate;
DELETE FROM _cme_schema_migrations WHERE version = 41;

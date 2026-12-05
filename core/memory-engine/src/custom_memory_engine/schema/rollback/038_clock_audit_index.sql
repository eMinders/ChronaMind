-- Clock receipts survive the downgrade to migration 37.
DROP INDEX audit_event_clock_user_idx;
DELETE FROM _cme_schema_migrations WHERE version = 38;

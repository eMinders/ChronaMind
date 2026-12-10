-- Rollback for migration 40: restore export_snapshot.scope_paths CHECK constraint to BETWEEN 1 AND 8.
-- Existing manifests with more than 8 scope_paths fail the restored CHECK atomically.
ALTER TABLE export_snapshot DROP CONSTRAINT export_snapshot_scope_paths_check;
ALTER TABLE export_snapshot ADD CONSTRAINT export_snapshot_scope_paths_check
  CHECK (pg_catalog.array_length(scope_paths, 1) BETWEEN 1 AND 8);
DELETE FROM _cme_schema_migrations WHERE version = 40;

-- Migration 40: widen export_snapshot.scope_paths CHECK constraint from 8 to 16 selectors (V2-D141).
--
-- Aligns the durable export manifest's persisted selector bound with API_V2.md §6 (`MAX_SELECTORS = 16`),
-- `scope.paths.MAX_READ_SCOPE_PREFIXES`, `host.service.MAX_READ_SELECTORS`, and `engine.export.MAX_EXPORT_SELECTORS`.
ALTER TABLE export_snapshot DROP CONSTRAINT export_snapshot_scope_paths_check;
ALTER TABLE export_snapshot ADD CONSTRAINT export_snapshot_scope_paths_check
  CHECK (pg_catalog.array_length(scope_paths, 1) BETWEEN 1 AND 16);

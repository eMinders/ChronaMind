-- Rollback of migration 35: restore migration 22's provenance function.
-- Run in one transaction, after which migration 35 is no longer recorded.

CREATE OR REPLACE FUNCTION enforce_provenance() RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
  current_status text;
  current_lifecycle text;
  current_layer text;
  current_kind text;
  current_method text;
  current_retirement_reason text;
BEGIN
  -- Judge what is committed: re-read the current row, and stop if it was deleted before commit.
  SELECT status, lifecycle, layer, kind, method_id, retirement_reason
    INTO current_status, current_lifecycle, current_layer, current_kind, current_method, current_retirement_reason
    FROM memory_version WHERE id = NEW.id;
  IF NOT FOUND THEN
    RETURN NEW;
  END IF;
  IF current_status IN ('active', 'archived')
     AND NOT (current_lifecycle = 'retired' AND current_retirement_reason = 'source_deleted') THEN
    IF NOT EXISTS (SELECT 1 FROM memory_evidence WHERE version_id = NEW.id)
       AND NOT EXISTS (SELECT 1 FROM memory_derivation WHERE derived_version_id = NEW.id) THEN
      RAISE EXCEPTION 'active_or_archived_version_requires_evidence_or_derivation'
        USING ERRCODE = 'P0001';
    END IF;
  END IF;
  IF current_status = 'active' THEN
    IF current_lifecycle IN ('observed', 'asserted')
       AND NOT EXISTS (SELECT 1 FROM memory_evidence WHERE version_id = NEW.id) THEN
      RAISE EXCEPTION 'lifecycle_requires_evidence_record' USING ERRCODE = 'P0001';
    END IF;
    IF current_lifecycle = 'inferred' THEN
      IF current_layer <> 'persona'
         AND NOT EXISTS (SELECT 1 FROM memory_derivation WHERE derived_version_id = NEW.id) THEN
        RAISE EXCEPTION 'inferred_requires_derivation_record' USING ERRCODE = 'P0001';
      END IF;
      IF current_method IS NULL THEN
        RAISE EXCEPTION 'inferred_requires_method_record' USING ERRCODE = 'P0001';
      END IF;
    END IF;
    IF current_kind = 'abstraction'
       AND NOT EXISTS (SELECT 1 FROM abstraction_stats WHERE version_id = NEW.id) THEN
      RAISE EXCEPTION 'abstraction_requires_a_ledger' USING ERRCODE = 'P0001';
    END IF;
  END IF;
  RETURN NEW;
END
$$;

DO $pin$
DECLARE
  engine_schema text := pg_catalog.current_schema();
BEGIN
  EXECUTE pg_catalog.format(
    'ALTER FUNCTION %I.enforce_provenance() SET search_path = %I, pg_catalog, pg_temp', engine_schema, engine_schema
  );
END
$pin$;

DELETE FROM _cme_schema_migrations WHERE version = 35;

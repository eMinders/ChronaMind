DO $bypass$
BEGIN
  IF NOT (SELECT rolsuper OR rolbypassrls FROM pg_catalog.pg_roles WHERE rolname = current_user) THEN
    RAISE EXCEPTION 'rollback_requires_bypassrls' USING ERRCODE = '42501';
  END IF;
END
$bypass$;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM entity WHERE embedding_384 IS NOT NULL OR embedding_768 IS NOT NULL
             OR embedding_1536 IS NOT NULL OR embedding_3072 IS NOT NULL)
     AND COALESCE(pg_catalog.current_setting('cme.rollback_discard', true), '') <> 'entity_embedding_slots' THEN
    RAISE EXCEPTION 'm43_rollback_refused_entity_vectors_exist' USING ERRCODE = 'P0001';
  END IF;
END
$$;

-- The migration-43 pairing check requires a model while any slot has a vector.
-- Drop it before clearing model markers for an explicitly discarded new slot.
ALTER TABLE entity DROP CONSTRAINT entity_embedding_model_paired;

-- Explicit discard drops every vector slot. Clear the model marker as well so the
-- restored version-42 pairing constraint remains valid for rows whose vector lived
-- in one of the slots being removed.
UPDATE entity SET embedding_model = NULL
WHERE COALESCE(pg_catalog.current_setting('cme.rollback_discard', true), '') = 'entity_embedding_slots'
  AND (embedding_384 IS NOT NULL OR embedding_768 IS NOT NULL OR embedding_1536 IS NOT NULL OR embedding_3072 IS NOT NULL);

DROP INDEX entity_embedding_384_hnsw_idx;
DROP INDEX entity_embedding_768_hnsw_idx;
DROP INDEX entity_embedding_1536_hnsw_idx;
DROP INDEX entity_embedding_3072_hnsw_idx;
ALTER TABLE entity DROP CONSTRAINT entity_embedding_exactly_one_vector_check;
ALTER TABLE entity DROP CONSTRAINT entity_embedding_slot_dimensions_check;
ALTER TABLE entity DROP COLUMN embedding_384, DROP COLUMN embedding_768, DROP COLUMN embedding_1536, DROP COLUMN embedding_3072;
ALTER TABLE entity ADD CONSTRAINT entity_embedding_model_paired CHECK (
  (embedding_1024 IS NULL AND embedding_model IS NULL)
  OR (embedding_1024 IS NOT NULL AND embedding_model IS NOT NULL AND btrim(embedding_model) <> '')
);
DELETE FROM _cme_schema_migrations WHERE version = 43;

-- Rollback of migration 43: the entity dimension slots for embedding cutovers.
-- Run in ONE transaction; restores the version-42 schema. Roll back later migrations first.
--
-- It REFUSES while any entity carries a vector in a new slot (`m43_rollback_refused_entity_vectors_exist`), like the
-- migration-26 rollback: those vectors and their model ids are not recomputable from the schema. The operator
-- acknowledges the loss by name in the same transaction:
--
--   SET LOCAL cme.rollback_discard = 'entity_embedding_cutover';
--
-- This rollback's data guard must see every tenant's rows. Under FORCE ROW LEVEL SECURITY a role that cannot bypass it
-- sees none, so the guard would pass on an empty view. Such a role is refused first.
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
     AND COALESCE(pg_catalog.current_setting('cme.rollback_discard', true), '') <> 'entity_embedding_cutover' THEN
    RAISE EXCEPTION 'm43_rollback_refused_entity_vectors_exist' USING ERRCODE = 'P0001';
  END IF;
END
$$;

DROP INDEX entity_embedding_384_hnsw_idx;
DROP INDEX entity_embedding_768_hnsw_idx;
DROP INDEX entity_embedding_1536_hnsw_idx;
DROP INDEX entity_embedding_3072_hnsw_idx;
ALTER TABLE entity DROP CONSTRAINT entity_embedding_exactly_one_vector_check;
ALTER TABLE entity DROP CONSTRAINT entity_embedding_slot_dimensions_check;
ALTER TABLE entity DROP CONSTRAINT IF EXISTS entity_embedding_model_paired;
ALTER TABLE entity DROP COLUMN embedding_384, DROP COLUMN embedding_768, DROP COLUMN embedding_1536, DROP COLUMN embedding_3072;

-- Discarded rows that held only a new-slot vector still carry a model id; with no 1024 vector it must be cleared
-- before the version-42 pairing check can be restored.
UPDATE entity SET embedding_model = NULL WHERE embedding_1024 IS NULL AND embedding_model IS NOT NULL;

-- Restore the version-42 pairing check (from migration 26), so direct writes cannot pair a vector with no model or a
-- model with no vector.
ALTER TABLE entity ADD CONSTRAINT entity_embedding_model_paired CHECK (
  (embedding_1024 IS NULL AND embedding_model IS NULL)
  OR (embedding_1024 IS NOT NULL AND embedding_model IS NOT NULL AND btrim(embedding_model) <> '')
);

DELETE FROM _cme_schema_migrations WHERE version = 43;

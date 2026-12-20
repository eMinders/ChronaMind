DROP INDEX entity_embedding_384_hnsw_idx;
DROP INDEX entity_embedding_768_hnsw_idx;
DROP INDEX entity_embedding_1536_hnsw_idx;
DROP INDEX entity_embedding_3072_hnsw_idx;
ALTER TABLE entity DROP CONSTRAINT entity_embedding_exactly_one_vector_check;
ALTER TABLE entity DROP CONSTRAINT entity_embedding_slot_dimensions_check;
ALTER TABLE entity DROP COLUMN embedding_384, DROP COLUMN embedding_768, DROP COLUMN embedding_1536, DROP COLUMN embedding_3072;
DELETE FROM _cme_schema_migrations WHERE version = 43;

-- Migration 43: V2-D142 entity dimension slots for embedding cutovers.
-- Existing 1024d data remains in place. Each entity row carries at most one vector, while all supported
-- dimensions can be selected by the configured entity embedder.
ALTER TABLE entity
  ADD COLUMN embedding_384 vector(384),
  ADD COLUMN embedding_768 halfvec(768),
  ADD COLUMN embedding_1536 halfvec(1536),
  ADD COLUMN embedding_3072 halfvec(3072);

ALTER TABLE entity DROP CONSTRAINT entity_embedding_model_paired;
ALTER TABLE entity ADD CONSTRAINT entity_embedding_model_paired CHECK (
  ((embedding_384 IS NULL AND embedding_768 IS NULL AND embedding_1024 IS NULL AND
    embedding_1536 IS NULL AND embedding_3072 IS NULL) AND embedding_model IS NULL)
  OR ((embedding_384 IS NOT NULL OR embedding_768 IS NOT NULL OR embedding_1024 IS NOT NULL OR
    embedding_1536 IS NOT NULL OR embedding_3072 IS NOT NULL) AND embedding_model IS NOT NULL AND btrim(embedding_model) <> '')
);

ALTER TABLE entity
  ADD CONSTRAINT entity_embedding_exactly_one_vector_check CHECK (
    (embedding_384 IS NOT NULL)::int + (embedding_768 IS NOT NULL)::int +
    (embedding_1024 IS NOT NULL)::int + (embedding_1536 IS NOT NULL)::int +
    (embedding_3072 IS NOT NULL)::int <= 1
  ),
  ADD CONSTRAINT entity_embedding_slot_dimensions_check CHECK (
    (embedding_384 IS NULL OR vector_dims(embedding_384) = 384) AND
    (embedding_768 IS NULL OR vector_dims(embedding_768) = 768) AND
    (embedding_1024 IS NULL OR vector_dims(embedding_1024) = 1024) AND
    (embedding_1536 IS NULL OR vector_dims(embedding_1536) = 1536) AND
    (embedding_3072 IS NULL OR vector_dims(embedding_3072) = 3072)
  );

CREATE INDEX entity_embedding_384_hnsw_idx ON entity USING hnsw (embedding_384 vector_cosine_ops)
  WHERE embedding_384 IS NOT NULL;
CREATE INDEX entity_embedding_768_hnsw_idx ON entity USING hnsw (embedding_768 halfvec_cosine_ops)
  WHERE embedding_768 IS NOT NULL;
CREATE INDEX entity_embedding_1536_hnsw_idx ON entity USING hnsw (embedding_1536 halfvec_cosine_ops)
  WHERE embedding_1536 IS NOT NULL;
CREATE INDEX entity_embedding_3072_hnsw_idx ON entity USING hnsw (embedding_3072 halfvec_cosine_ops)
  WHERE embedding_3072 IS NOT NULL;

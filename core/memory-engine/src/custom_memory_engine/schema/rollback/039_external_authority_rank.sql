-- Rollback of migration 39: restore migration 24's turn-only authority_rank expression.
-- Run in ONE transaction; restores the version-38 schema.
--
-- DATA IMPACT: `authority_rank` is a derived generated column recomputed from `source_type` and
-- `evidence_role`. Rolling back restores the version-24 derivation where non-turn sources map to
-- rank 3 (`THIRD_PARTY`); no stored `source_type` or `evidence_role` values are lost.

ALTER TABLE memory_evidence DROP COLUMN IF EXISTS authority_rank;
ALTER TABLE memory_evidence ADD COLUMN authority_rank smallint GENERATED ALWAYS AS (
  CASE
    WHEN source_type <> 'turn' THEN 3
    WHEN evidence_role = 'user' THEN 0
    WHEN evidence_role = 'system' THEN 1
    WHEN evidence_role = 'assistant' THEN 2
    ELSE 3
  END
) STORED;

DELETE FROM _cme_schema_migrations WHERE version = 39;

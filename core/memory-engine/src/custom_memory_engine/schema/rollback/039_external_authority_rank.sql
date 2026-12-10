-- Rollback of migration 39: restore migration 24's turn-only authority_rank expression.
-- Run in ONE transaction; restores the version-38 schema.
--
-- DATA IMPACT: `authority_rank` is a derived generated column recomputed from `source_type` and
-- `evidence_role`. Rolling back restores the version-24 derivation where non-turn sources map to
-- rank 3 (`THIRD_PARTY`); no stored `source_type` or `evidence_role` values are lost.

ALTER TABLE memory_evidence DROP COLUMN IF EXISTS authority_rank;
ALTER TABLE memory_evidence RENAME COLUMN _authority_rank_v24 TO authority_rank;

DELETE FROM _cme_schema_migrations WHERE version = 39;

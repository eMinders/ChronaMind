-- Migration 39: preserve authenticated source role in authority_rank (V2-D140).
--
-- Migration 24 derived `memory_evidence.authority_rank` as `3` (THIRD_PARTY) for every non-turn
-- source regardless of `evidence_role`. When an authenticated application writes an `external`
-- source carrying an explicit `role` (`user`, `system`, `assistant`), `api/ingest_handlers.py`
-- previously dropped `role` and PostgreSQL forced `authority_rank = 3`, demoting the user's own
-- statements to third-party authority and leaving them unable to outrank weaker sources under the
-- authority ladder (`semantic/authority.py`).
--
-- Update `authority_rank` so `external` sources with an explicit authenticated speaker role
-- (`user`, `system`, `assistant`) receive the same rank as a `turn` with that role, while
-- `external` sources without a speaker role (e.g. `'primary'` or unrecognised roles) and all
-- `tool`, `file`, and `event` sources remain rank `3` (`THIRD_PARTY`).
--
-- `authority_rank` remains a stored generated column, so no runtime statement can forge it directly.

-- Preserve the original v24 generated column under a private compatibility name so rolling back
-- migration 39 restores the exact physical `attnum` expected by v38 catalog fingerprints.
ALTER TABLE memory_evidence RENAME COLUMN authority_rank TO _authority_rank_v24;
ALTER TABLE memory_evidence ADD COLUMN authority_rank smallint GENERATED ALWAYS AS (
  CASE
    WHEN source_type IN ('turn', 'external') AND evidence_role = 'user' THEN 0
    WHEN source_type IN ('turn', 'external') AND evidence_role = 'system' THEN 1
    WHEN source_type IN ('turn', 'external') AND evidence_role = 'assistant' THEN 2
    ELSE 3
  END
) STORED;

DO $verify$
DECLARE
  col_def text;
BEGIN
  SELECT pg_catalog.pg_get_expr(d.adbin, d.adrelid) INTO col_def
  FROM pg_catalog.pg_attribute a
  JOIN pg_catalog.pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
  WHERE a.attrelid = 'memory_evidence'::regclass
    AND a.attname = 'authority_rank'
    AND a.attgenerated = 's'
    AND NOT a.attisdropped;

  IF col_def IS NULL OR col_def NOT LIKE '%external%' THEN
    RAISE EXCEPTION 'migration_039_postcondition_failed: authority_rank does not preserve external speaker roles';
  END IF;
END
$verify$;

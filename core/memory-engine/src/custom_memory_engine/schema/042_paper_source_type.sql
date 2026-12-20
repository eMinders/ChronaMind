-- Migration 42: admit paper as a declared evidence source (V2-D41).
--
-- Paper references use the same external-reference shape as tool, file and event
-- evidence. Existing rows are unchanged and no source type is backfilled.

ALTER TABLE memory_evidence
  DROP CONSTRAINT memory_evidence_source_type_check,
  ADD CONSTRAINT memory_evidence_source_type_check
    CHECK (source_type IN ('turn', 'external', 'tool', 'file', 'event', 'paper'));

ALTER TABLE memory_evidence
  DROP CONSTRAINT memory_evidence_turn_source_check,
  ADD CONSTRAINT memory_evidence_turn_source_check CHECK (
    (source_type = 'turn' AND turn_id IS NOT NULL AND source_ref = turn_id AND span = evidence_span)
    OR (source_type IN ('external', 'tool', 'file', 'event', 'paper') AND turn_id IS NULL)
  );

CREATE OR REPLACE FUNCTION sync_memory_evidence_source() RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
  turn_content text;
BEGIN
  IF NEW.source_type IS NULL THEN
    IF NEW.turn_id IS NULL THEN
      RAISE EXCEPTION 'evidence_source_required' USING ERRCODE = 'P0001';
    END IF;
    SELECT content INTO turn_content FROM turn WHERE id = NEW.turn_id AND user_id = NEW.user_id;
    NEW.source_type := 'turn';
    NEW.source_ref := NEW.turn_id;
    NEW.span := NEW.evidence_span;
    NEW.content_hash := CASE WHEN turn_content IS NULL THEN repeat('0', 64) ELSE encode(
      sha256(convert_to(
        replace(replace(normalize(turn_content, NFC), E'\r\n', E'\n'), E'\r', E'\n'), 'UTF8'
      )), 'hex'
    ) END;
    RETURN NEW;
  END IF;

  IF NEW.source_type IN ('external', 'tool', 'file', 'event', 'paper') THEN
    IF NEW.turn_id IS NOT NULL THEN
      RAISE EXCEPTION 'external_source_has_no_turn' USING ERRCODE = 'P0001';
    END IF;
    IF NEW.evidence_span IS NULL THEN
      NEW.evidence_span := NEW.span;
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
    'ALTER FUNCTION %I.sync_memory_evidence_source() SET search_path = %I, pg_catalog, pg_temp',
    engine_schema, engine_schema
  );
END
$pin$;

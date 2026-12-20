-- Migration 44: expose the bounded embedding_backfill job kind in deployment queue telemetry.
-- Migration 41 intentionally collapsed open-ended kinds to _unknown. The backfill worker is now
-- a first-party kind, so preserve its label while continuing to collapse arbitrary custom kinds.


CREATE OR REPLACE FUNCTION sync_queue_metrics_insert() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT CASE WHEN kind IN ('semantic_extraction', 'index_rebuild', 'embedding_backfill') THEN kind ELSE '_unknown' END AS metric_kind,
           status, count(*)::bigint AS delta
      FROM new_rows
     GROUP BY 1, 2
  LOOP
    PERFORM add_queue_delta(rec.metric_kind, rec.status, rec.delta);
  END LOOP;
  RETURN NULL;
END
$$;

CREATE OR REPLACE FUNCTION sync_queue_metrics_update() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT CASE WHEN kind IN ('semantic_extraction', 'index_rebuild', 'embedding_backfill') THEN kind ELSE '_unknown' END AS metric_kind,
           status, sum(delta)::bigint AS delta
      FROM (
        SELECT kind, status, -1::bigint AS delta FROM old_rows
        UNION ALL
        SELECT kind, status, 1::bigint AS delta FROM new_rows
      ) AS combined
     GROUP BY 1, 2
    HAVING sum(delta) <> 0
  LOOP
    PERFORM add_queue_delta(rec.metric_kind, rec.status, rec.delta);
  END LOOP;
  RETURN NULL;
END
$$;

CREATE OR REPLACE FUNCTION sync_queue_metrics_delete() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT CASE WHEN kind IN ('semantic_extraction', 'index_rebuild', 'embedding_backfill') THEN kind ELSE '_unknown' END AS metric_kind,
           status, -count(*)::bigint AS delta
      FROM old_rows
     GROUP BY 1, 2
  LOOP
    PERFORM add_queue_delta(rec.metric_kind, rec.status, rec.delta);
  END LOOP;
  RETURN NULL;
END
$$;

-- Recompute from source rows so already-queued backfill jobs are reported under their own kind.
-- Keep the published allowlist closed to arbitrary job.kind values.
DO $rebuild$
BEGIN
  -- Keep job writes and their trigger deltas out until the aggregate snapshot is replaced.
  LOCK TABLE job IN SHARE ROW EXCLUSIVE MODE;
  DELETE FROM queue_metrics_aggregate;
  INSERT INTO queue_metrics_aggregate (kind, status, job_count, updated_at)
  SELECT CASE WHEN kind IN ('semantic_extraction', 'index_rebuild', 'embedding_backfill')
              THEN kind ELSE '_unknown' END AS metric_kind,
         status, count(*)::bigint, statement_timestamp()
    FROM job
   GROUP BY 1, 2;
END
$rebuild$;

-- CREATE OR REPLACE must retain the same pinned resolution and public-execute policy as migration 41.
DO $pin$
DECLARE
  engine_schema text := pg_catalog.current_schema();
  fn text;
BEGIN
  FOREACH fn IN ARRAY ARRAY[
    'sync_queue_metrics_insert',
    'sync_queue_metrics_update',
    'sync_queue_metrics_delete'
  ]
  LOOP
    EXECUTE pg_catalog.format(
      'ALTER FUNCTION %I.%I() SET search_path = %I, pg_catalog, pg_temp',
      engine_schema, fn, engine_schema
    );
    EXECUTE pg_catalog.format(
      'REVOKE ALL ON FUNCTION %I.%I() FROM PUBLIC',
      engine_schema, fn
    );
  END LOOP;
END
$pin$;

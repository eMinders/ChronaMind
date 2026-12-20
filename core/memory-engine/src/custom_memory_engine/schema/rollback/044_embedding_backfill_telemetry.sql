-- Rollback for migration 44: restore migration 41’s allowlist and refresh aggregate attribution.
CREATE OR REPLACE FUNCTION sync_queue_metrics_insert() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT CASE WHEN kind IN ('semantic_extraction', 'index_rebuild') THEN kind ELSE '_unknown' END AS metric_kind,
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
    SELECT CASE WHEN kind IN ('semantic_extraction', 'index_rebuild') THEN kind ELSE '_unknown' END AS metric_kind,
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
    SELECT CASE WHEN kind IN ('semantic_extraction', 'index_rebuild') THEN kind ELSE '_unknown' END AS metric_kind,
           status, -count(*)::bigint AS delta
      FROM old_rows
     GROUP BY 1, 2
  LOOP
    PERFORM add_queue_delta(rec.metric_kind, rec.status, rec.delta);
  END LOOP;
  RETURN NULL;
END
$$;

DO $rebuild$
BEGIN
  LOCK TABLE job IN SHARE ROW EXCLUSIVE MODE;
  DELETE FROM queue_metrics_aggregate;
  INSERT INTO queue_metrics_aggregate (kind, status, job_count, updated_at)
  SELECT CASE WHEN kind IN ('semantic_extraction', 'index_rebuild') THEN kind ELSE '_unknown' END AS metric_kind,
         status, count(*)::bigint, statement_timestamp()
    FROM job
   GROUP BY 1, 2;
END
$rebuild$;
DELETE FROM _cme_schema_migrations WHERE version = 44;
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

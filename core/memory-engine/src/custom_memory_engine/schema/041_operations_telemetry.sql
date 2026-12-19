-- Migration 41: least-privilege operational telemetry without BYPASSRLS (V2-D144, T-45, T-48).
--
-- `job` and `deletion_request` enforce FORCE ROW LEVEL SECURITY, so a non-BYPASSRLS host login sees zero rows and
-- previously had to report `cme_queue_metrics_available 0`. Adding a BYPASSRLS privilege to the HTTP host violates
-- least privilege (T-45), while a SECURITY DEFINER reader still cannot see across tenants when the schema owner itself
-- is NOSUPERUSER NOBYPASSRLS.
--
-- Instead, statement-level SECURITY DEFINER triggers on `job` and `deletion_request` maintain content-free,
-- tenant-free deployment aggregates in dedicated tables (`queue_metrics_aggregate`, `erasure_journal_status`), and
-- scheduled maintenance records its latest non-dry-run summary in `maintenance_status`. The restricted runtime role
-- receives SELECT only on these three tables — zero tenant identifiers, zero content, zero write ability, and zero
-- weakening of FORCE ROW LEVEL SECURITY on any tenant table.

-- job.kind is open text. Collapse custom kinds before they enter the shared table.
-- Lock in lifecycle order across statements. A single-transaction worker holds queued and running
-- through completion, so a separate completion must lock running before either terminal counter.
CREATE TABLE queue_metrics_aggregate (
  kind       text NOT NULL,
  status     text NOT NULL,
  job_count  bigint NOT NULL CHECK (job_count >= 0),
  updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
  PRIMARY KEY (kind, status)
);

CREATE TABLE erasure_journal_status (
  id                   smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  completed_deletions  bigint NOT NULL DEFAULT 0 CHECK (completed_deletions >= 0),
  latest_deletion_at   timestamptz,
  oldest_unexported_at timestamptz,
  exported_deletions   bigint NOT NULL DEFAULT 0 CHECK (exported_deletions >= 0),
  last_exported_at     timestamptz,
  updated_at           timestamptz NOT NULL DEFAULT statement_timestamp()
);

CREATE TABLE maintenance_status (
  id                  smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  status              text NOT NULL CHECK (status IN ('never_run', 'ok', 'degraded', 'failed')),
  last_run_at         timestamptz,
  last_success_at     timestamptz,
  duration_seconds    double precision NOT NULL DEFAULT 0 CHECK (duration_seconds >= 0),
  tenants_total       integer NOT NULL DEFAULT 0 CHECK (tenants_total >= 0),
  failed_tenants      integer NOT NULL DEFAULT 0 CHECK (failed_tenants >= 0),
  expired_total       bigint NOT NULL DEFAULT 0 CHECK (expired_total >= 0),
  purged_total        bigint NOT NULL DEFAULT 0 CHECK (purged_total >= 0),
  jobs_enqueued_total bigint NOT NULL DEFAULT 0 CHECK (jobs_enqueued_total >= 0),
  runs_total          bigint NOT NULL DEFAULT 0 CHECK (runs_total >= 0),
  failures_total      bigint NOT NULL DEFAULT 0 CHECK (failures_total >= 0),
  updated_at          timestamptz NOT NULL DEFAULT statement_timestamp()
);

CREATE FUNCTION sync_queue_metrics_insert() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
  rec record;
  now_ts timestamptz := statement_timestamp();
BEGIN
  FOR rec IN
    SELECT CASE WHEN kind IN ('semantic_extraction', 'index_rebuild') THEN kind ELSE '_unknown' END AS metric_kind,
           status, count(*)::bigint AS delta
      FROM new_rows
     GROUP BY 1, 2
     ORDER BY 1, CASE status WHEN 'queued' THEN 1 WHEN 'running' THEN 2 ELSE 3 END, status
  LOOP
    INSERT INTO queue_metrics_aggregate (kind, status, job_count, updated_at)
    VALUES (rec.metric_kind, rec.status, rec.delta, now_ts)
    ON CONFLICT (kind, status) DO UPDATE
      SET job_count = queue_metrics_aggregate.job_count + EXCLUDED.job_count,
          updated_at = now_ts;
  END LOOP;
  RETURN NULL;
END
$$;

CREATE FUNCTION sync_queue_metrics_update() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
  rec record;
  now_ts timestamptz := statement_timestamp();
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
     ORDER BY 1, CASE status WHEN 'queued' THEN 1 WHEN 'running' THEN 2 ELSE 3 END, status
  LOOP
    IF rec.delta > 0 THEN
      INSERT INTO queue_metrics_aggregate (kind, status, job_count, updated_at)
      VALUES (rec.metric_kind, rec.status, rec.delta, now_ts)
      ON CONFLICT (kind, status) DO UPDATE
        SET job_count = queue_metrics_aggregate.job_count + EXCLUDED.job_count,
            updated_at = now_ts;
    ELSE
      UPDATE queue_metrics_aggregate
         SET job_count = job_count + rec.delta,
             updated_at = now_ts
       WHERE kind = rec.metric_kind AND status = rec.status;
    END IF;
  END LOOP;
  RETURN NULL;
END
$$;

CREATE FUNCTION sync_queue_metrics_delete() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
  rec record;
  now_ts timestamptz := statement_timestamp();
BEGIN
  FOR rec IN
    SELECT CASE WHEN kind IN ('semantic_extraction', 'index_rebuild') THEN kind ELSE '_unknown' END AS metric_kind,
           status, count(*)::bigint AS delta
      FROM old_rows
     GROUP BY 1, 2
     ORDER BY 1, CASE status WHEN 'queued' THEN 1 WHEN 'running' THEN 2 ELSE 3 END, status
  LOOP
    UPDATE queue_metrics_aggregate
       SET job_count = job_count - rec.delta,
           updated_at = now_ts
     WHERE kind = rec.metric_kind AND status = rec.status;
  END LOOP;
  RETURN NULL;
END
$$;

CREATE FUNCTION sync_erasure_journal_insert() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
  added bigint;
  newest timestamptz;
  now_ts timestamptz := statement_timestamp();
BEGIN
  SELECT count(*)::bigint, max(requested_at)
    INTO added, newest
    FROM new_rows
   WHERE status = 'completed';
  IF added > 0 THEN
    INSERT INTO erasure_journal_status (
      id, completed_deletions, latest_deletion_at, oldest_unexported_at,
      exported_deletions, last_exported_at, updated_at
    )
    VALUES (1, added, newest, now_ts, 0, NULL, now_ts)
    ON CONFLICT (id) DO UPDATE
      SET completed_deletions = erasure_journal_status.completed_deletions + EXCLUDED.completed_deletions,
          latest_deletion_at = GREATEST(erasure_journal_status.latest_deletion_at, EXCLUDED.latest_deletion_at),
          oldest_unexported_at = COALESCE(erasure_journal_status.oldest_unexported_at, now_ts),
          updated_at = now_ts;
  END IF;
  RETURN NULL;
END
$$;

CREATE FUNCTION sync_erasure_journal_update() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
  old_completed bigint;
  new_completed bigint;
  delta bigint;
  newest timestamptz;
  now_ts timestamptz := statement_timestamp();
BEGIN
  SELECT count(*)::bigint INTO old_completed FROM old_rows WHERE status = 'completed';
  SELECT count(*)::bigint, max(requested_at) INTO new_completed, newest FROM new_rows WHERE status = 'completed';
  delta := new_completed - old_completed;
  IF delta > 0 THEN
    INSERT INTO erasure_journal_status (
      id, completed_deletions, latest_deletion_at, oldest_unexported_at,
      exported_deletions, last_exported_at, updated_at
    )
    VALUES (1, delta, newest, now_ts, 0, NULL, now_ts)
    ON CONFLICT (id) DO UPDATE
      SET completed_deletions = erasure_journal_status.completed_deletions + EXCLUDED.completed_deletions,
          latest_deletion_at = GREATEST(erasure_journal_status.latest_deletion_at, EXCLUDED.latest_deletion_at),
          oldest_unexported_at = COALESCE(erasure_journal_status.oldest_unexported_at, now_ts),
          updated_at = now_ts;
  ELSIF delta < 0 THEN
    UPDATE erasure_journal_status
       SET completed_deletions = GREATEST(0, completed_deletions + delta),
           exported_deletions = LEAST(exported_deletions, GREATEST(0, completed_deletions + delta)),
           oldest_unexported_at = CASE
             WHEN GREATEST(0, completed_deletions + delta)
                  <= LEAST(exported_deletions, GREATEST(0, completed_deletions + delta))
               THEN NULL
             ELSE oldest_unexported_at
           END,
           updated_at = now_ts
     WHERE id = 1;
  END IF;
  RETURN NULL;
END
$$;

CREATE FUNCTION sync_erasure_journal_delete() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
  removed bigint;
  now_ts timestamptz := statement_timestamp();
BEGIN
  SELECT count(*)::bigint INTO removed FROM old_rows WHERE status = 'completed';
  IF removed > 0 THEN
    UPDATE erasure_journal_status
       SET completed_deletions = GREATEST(0, completed_deletions - removed),
           exported_deletions = LEAST(exported_deletions, GREATEST(0, completed_deletions - removed)),
           oldest_unexported_at = CASE
             WHEN GREATEST(0, completed_deletions - removed)
                  <= LEAST(exported_deletions, GREATEST(0, completed_deletions - removed))
               THEN NULL
             ELSE oldest_unexported_at
           END,
           updated_at = now_ts
     WHERE id = 1;
  END IF;
  RETURN NULL;
END
$$;

CREATE TRIGGER trg_job_queue_metrics_insert
  AFTER INSERT ON job
  REFERENCING NEW TABLE AS new_rows
  FOR EACH STATEMENT
  EXECUTE FUNCTION sync_queue_metrics_insert();

CREATE TRIGGER trg_job_queue_metrics_update
  AFTER UPDATE ON job
  REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows
  FOR EACH STATEMENT
  EXECUTE FUNCTION sync_queue_metrics_update();

CREATE TRIGGER trg_job_queue_metrics_delete
  AFTER DELETE ON job
  REFERENCING OLD TABLE AS old_rows
  FOR EACH STATEMENT
  EXECUTE FUNCTION sync_queue_metrics_delete();

CREATE TRIGGER trg_deletion_request_journal_insert
  AFTER INSERT ON deletion_request
  REFERENCING NEW TABLE AS new_rows
  FOR EACH STATEMENT
  EXECUTE FUNCTION sync_erasure_journal_insert();

CREATE TRIGGER trg_deletion_request_journal_update
  AFTER UPDATE ON deletion_request
  REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows
  FOR EACH STATEMENT
  EXECUTE FUNCTION sync_erasure_journal_update();

CREATE TRIGGER trg_deletion_request_journal_delete
  AFTER DELETE ON deletion_request
  REFERENCING OLD TABLE AS old_rows
  FOR EACH STATEMENT
  EXECUTE FUNCTION sync_erasure_journal_delete();

-- Backfill existing rows inside the migration transaction (the runner lifts FORCE RLS atomically for upgrades).
INSERT INTO queue_metrics_aggregate (kind, status, job_count, updated_at)
SELECT CASE WHEN kind IN ('semantic_extraction', 'index_rebuild') THEN kind ELSE '_unknown' END AS metric_kind,
       status, count(*)::bigint, statement_timestamp()
  FROM job
 GROUP BY 1, 2;

INSERT INTO erasure_journal_status (
  id, completed_deletions, latest_deletion_at, oldest_unexported_at,
  exported_deletions, last_exported_at, updated_at
)
SELECT 1, count(*)::bigint, max(requested_at), min(requested_at), 0, NULL, statement_timestamp()
  FROM deletion_request
 WHERE status = 'completed'
HAVING count(*) > 0;

DO $pin$
DECLARE
  engine_schema text := pg_catalog.current_schema();
  fn text;
BEGIN
  FOREACH fn IN ARRAY ARRAY[
    'sync_queue_metrics_insert',
    'sync_queue_metrics_update',
    'sync_queue_metrics_delete',
    'sync_erasure_journal_insert',
    'sync_erasure_journal_update',
    'sync_erasure_journal_delete'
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

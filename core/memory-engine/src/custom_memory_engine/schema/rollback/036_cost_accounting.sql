-- Run within a transaction. Take the lock before checking so a concurrent writer cannot lose a new event.
LOCK TABLE cost_event IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
  IF NOT (SELECT rolsuper OR rolbypassrls FROM pg_catalog.pg_roles WHERE rolname = current_user) THEN
    RAISE EXCEPTION 'rollback_requires_bypassrls' USING ERRCODE = '42501';
  END IF;
  IF EXISTS (SELECT 1 FROM cost_event)
     AND current_setting('cme.rollback_discard', true) IS DISTINCT FROM 'cost_event' THEN
    RAISE EXCEPTION 'rollback_would_discard_cost_events';
  END IF;
END
$$;
DROP TABLE cost_event;
DELETE FROM _cme_schema_migrations WHERE version = 36;

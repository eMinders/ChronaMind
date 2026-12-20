-- Run as the API login against the engine database on PostgreSQL 16+.
-- Use OIDs: missing schema USAGE and forced RLS must not hide a grant.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_catalog.pg_class
        WHERE relnamespace = 'cme_engine'::regnamespace AND relname = 'job' AND relkind IN ('r', 'p')
    ) THEN
        RAISE EXCEPTION 'engine_schema_not_migrated';
    END IF;

    -- has_*_privilege includes PUBLIC and inherited grants. Also check roles
    -- available through SET ROLE, even when the login has NOINHERIT.
    IF EXISTS (
        SELECT FROM pg_catalog.pg_class AS t
        CROSS JOIN pg_catalog.pg_roles AS r
        WHERE t.relnamespace = 'cme_engine'::regnamespace AND t.relkind IN ('r', 'p', 'f', 'v', 'm')
          AND (r.rolname = current_user OR pg_catalog.pg_has_role(current_user, r.oid, 'SET'))
          AND (pg_catalog.has_table_privilege(r.oid, t.oid, 'SELECT, INSERT, UPDATE, DELETE')
               OR pg_catalog.has_any_column_privilege(r.oid, t.oid, 'SELECT, INSERT, UPDATE'))
    ) THEN
        RAISE EXCEPTION 'consumer_has_engine_privileges';
    END IF;
END $$;

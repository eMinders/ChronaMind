-- W5 engineering-preparation custody schema.
-- This file is intentionally outside custom_memory_engine/schema and is not a
-- production migration. Apply it only to a separately permissioned custody DB.

CREATE SCHEMA IF NOT EXISTS w5_pilot;

CREATE TABLE w5_pilot.attempt (
    attempt_id text PRIMARY KEY,
    suite text NOT NULL CHECK (suite IN ('P', 'U')),
    edition text NOT NULL CHECK (length(edition) > 0),
    operator_id text NOT NULL CHECK (length(operator_id) > 0),
    host_id text NOT NULL CHECK (length(host_id) > 0),
    claimed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    prediction_sha256 text CHECK (prediction_sha256 ~ '^[0-9a-f]{64}$'),
    prediction_count integer CHECK (prediction_count > 0),
    committed_at timestamptz,
    UNIQUE (suite, edition),
    CHECK ((committed_at IS NULL AND prediction_sha256 IS NULL AND prediction_count IS NULL)
        OR (committed_at IS NOT NULL AND prediction_sha256 IS NOT NULL AND prediction_count IS NOT NULL))
);

CREATE TABLE w5_pilot.prediction (
    attempt_id text NOT NULL REFERENCES w5_pilot.attempt(attempt_id),
    ordinal integer NOT NULL CHECK (ordinal > 0),
    payload jsonb NOT NULL,
    PRIMARY KEY (attempt_id, ordinal)
);

REVOKE ALL ON SCHEMA w5_pilot FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA w5_pilot FROM PUBLIC;

-- The operator can claim and append predictions. The scorer receives a
-- separate role that can read committed rows through a view only.
CREATE VIEW w5_pilot.committed_predictions AS
SELECT p.attempt_id, p.ordinal, p.payload
FROM w5_pilot.prediction AS p
JOIN w5_pilot.attempt AS a USING (attempt_id)
WHERE a.committed_at IS NOT NULL;

REVOKE ALL ON w5_pilot.committed_predictions FROM PUBLIC;

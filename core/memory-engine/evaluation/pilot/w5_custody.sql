-- Install transactionally in a dedicated custody database as its custodian.
-- Publisher and scorer are privilege groups. Grant each to separate ordinary
-- login roles, then enroll the two login names and frozen inputs per edition.
CREATE ROLE w5_publisher NOLOGIN;
CREATE ROLE w5_scorer NOLOGIN;
CREATE SCHEMA w5_pilot;
REVOKE ALL ON SCHEMA w5_pilot FROM PUBLIC;
GRANT USAGE ON SCHEMA w5_pilot TO w5_publisher, w5_scorer;

CREATE TABLE w5_pilot.edition (
    suite text NOT NULL CHECK (suite IN ('P', 'U')),
    edition text NOT NULL CHECK (edition <> ''),
    package_sha256 text NOT NULL CHECK (package_sha256 ~ '^[a-f0-9]{64}$'),
    publisher name NOT NULL,
    scorer name NOT NULL CHECK (scorer <> publisher),
    opens_at timestamptz NOT NULL,
    closes_at timestamptz NOT NULL CHECK (closes_at > opens_at),
    public_partition bytea NOT NULL,
    sealed_partition bytea NOT NULL,
    PRIMARY KEY (suite, edition)
);
-- Distinct opaque decision IDs in signed prediction order, including arm and budget.
CREATE TABLE w5_pilot.slot (
    suite text NOT NULL,
    edition text NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal > 0),
    decision_id text NOT NULL CHECK (decision_id <> ''),
    PRIMARY KEY (suite, edition, ordinal),
    UNIQUE (suite, edition, decision_id),
    FOREIGN KEY (suite, edition) REFERENCES w5_pilot.edition
);
CREATE TABLE w5_pilot.attempt (
    suite text NOT NULL,
    edition text NOT NULL,
    token uuid UNIQUE NOT NULL DEFAULT gen_random_uuid(),
    claimed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    claim_xid xid8 NOT NULL DEFAULT pg_current_xact_id(),
    PRIMARY KEY (suite, edition),
    FOREIGN KEY (suite, edition) REFERENCES w5_pilot.edition
);
CREATE TABLE w5_pilot.commitment (
    token uuid PRIMARY KEY REFERENCES w5_pilot.attempt(token),
    payload bytea NOT NULL,
    digest bytea GENERATED ALWAYS AS (sha256(payload)) STORED,
    committed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE FUNCTION w5_pilot.claim(s text, e text, package text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE issued uuid;
BEGIN
    INSERT INTO w5_pilot.attempt(suite, edition)
    SELECT suite, edition FROM w5_pilot.edition
    WHERE suite = s AND edition = e AND package_sha256 = package AND publisher = session_user
      AND clock_timestamp() BETWEEN opens_at AND closes_at
    ON CONFLICT DO NOTHING RETURNING token INTO issued;
    IF issued IS NULL THEN RAISE EXCEPTION 'claim_unavailable'; END IF;
    RETURN issued;
END $$;

CREATE FUNCTION w5_pilot.public_input(t uuid) RETURNS bytea
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT e.public_partition FROM w5_pilot.edition e JOIN w5_pilot.attempt a USING (suite, edition)
    WHERE a.token = t AND a.claim_xid <> pg_current_xact_id() AND e.publisher = session_user
      AND clock_timestamp() BETWEEN e.opens_at AND e.closes_at
$$;

CREATE FUNCTION w5_pilot.commit_grid(t uuid, predictions bytea) RETURNS bytea
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE s text; e text; grid jsonb; result bytea;
BEGIN
    SELECT a.suite, a.edition INTO STRICT s, e FROM w5_pilot.attempt a JOIN w5_pilot.edition ed USING (suite, edition)
    WHERE a.token = t AND a.claim_xid <> pg_current_xact_id() AND ed.publisher = session_user
      AND clock_timestamp() BETWEEN ed.opens_at AND ed.closes_at;
    grid := convert_from(predictions, 'UTF8')::jsonb;
    IF jsonb_typeof(grid) IS DISTINCT FROM 'array' OR jsonb_array_length(grid) = 0 THEN
        RAISE EXCEPTION 'empty_prediction_grid';
    END IF;
    IF EXISTS (
        SELECT 1 FROM jsonb_array_elements(grid) WITH ORDINALITY AS g(row, ordinal)
        FULL JOIN (SELECT ordinal, decision_id FROM w5_pilot.slot WHERE suite = s AND edition = e) expected USING (ordinal)
        WHERE expected.decision_id IS NULL OR jsonb_typeof(g.row->'id') IS DISTINCT FROM 'string'
           OR expected.decision_id IS DISTINCT FROM g.row->>'id' OR NOT (g.row ? 'decision')
    ) THEN RAISE EXCEPTION 'prediction_grid_mismatch'; END IF;
    INSERT INTO w5_pilot.commitment(token, payload) VALUES (t, predictions) RETURNING digest INTO result;
    RETURN result;
END $$;

CREATE VIEW w5_pilot.scoring_input WITH (security_barrier=true) AS
SELECT e.suite, e.edition, e.package_sha256, c.payload, c.digest, e.sealed_partition
FROM w5_pilot.edition e JOIN w5_pilot.attempt a USING (suite, edition)
JOIN w5_pilot.commitment c USING (token) WHERE e.scorer = session_user;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA w5_pilot FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA w5_pilot FROM PUBLIC;
GRANT EXECUTE ON FUNCTION w5_pilot.claim(text,text,text), w5_pilot.public_input(uuid), w5_pilot.commit_grid(uuid,bytea) TO w5_publisher;
GRANT SELECT ON w5_pilot.scoring_input TO w5_scorer;

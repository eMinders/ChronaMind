-- Install transactionally in a dedicated custody database as its custodian.
-- Publisher and scorer are privilege groups. Grant each to separate ordinary
-- login roles, then enroll the two login names and frozen inputs per edition.
CREATE ROLE w5_publisher NOLOGIN;
CREATE ROLE w5_scorer NOLOGIN;
CREATE ROLE w5_ledger_writer NOLOGIN;
CREATE ROLE w5_operation_recorder NOLOGIN;
CREATE SCHEMA w5_audit_transport;
CREATE EXTENSION dblink WITH SCHEMA w5_audit_transport;
REVOKE ALL ON SCHEMA w5_audit_transport FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA w5_audit_transport FROM PUBLIC;
-- The custodian provisions the endpoint and its owner-only user mapping before use.
CREATE SCHEMA w5_pilot;
REVOKE ALL ON SCHEMA w5_pilot FROM PUBLIC;
GRANT USAGE ON SCHEMA w5_pilot TO w5_publisher, w5_scorer, w5_ledger_writer, w5_operation_recorder;

-- The ledger is an independent append-only custody record. Its digest binds the
-- canonical fields and the previous row, so a gap or rewrite is detectable.
CREATE TABLE w5_pilot.access_ledger (
    sequence bigint PRIMARY KEY,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    actor name NOT NULL,
    actor_role text NOT NULL CHECK (actor_role <> ''),
    authority text NOT NULL CHECK (authority <> ''),
    action text NOT NULL CHECK (action IN (
        'generate', 'validate', 'claim', 'read', 'append', 'commit',
        'attempt', 'deny', 'copy', 'export', 'provider', 'ci', 'backup',
        'restore', 'provenance', 'reconcile', 'destroy', 'incident'
    )),
    suite text CHECK (suite IS NULL OR suite IN ('P', 'U')),
    edition text,
    object_digest bytea CHECK (object_digest IS NULL OR octet_length(object_digest) = 32),
    destination text,
    purpose text NOT NULL CHECK (purpose <> ''),
    outcome text NOT NULL CHECK (outcome IN ('success', 'denied', 'attempted', 'failed', 'incomplete')),
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    preceding_digest bytea,
    record_digest bytea NOT NULL CHECK (octet_length(record_digest) = 32),
    UNIQUE (record_digest)
);
CREATE INDEX access_ledger_edition_idx ON w5_pilot.access_ledger (suite, edition, sequence);
CREATE FUNCTION w5_pilot.refuse_ledger_mutation() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN RAISE EXCEPTION 'immutable_custody_record'; END $$;
CREATE TRIGGER immutable_access_ledger BEFORE UPDATE OR DELETE OR TRUNCATE
ON w5_pilot.access_ledger FOR EACH STATEMENT EXECUTE FUNCTION w5_pilot.refuse_ledger_mutation();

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
    grid_count integer NOT NULL CHECK (grid_count > 0),
    grid_sha256 bytea NOT NULL CHECK (octet_length(grid_sha256) = 32),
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
-- Journal chunks survive publisher failure. Each ordinal can be written once.
CREATE TABLE w5_pilot.prediction (
    token uuid NOT NULL REFERENCES w5_pilot.attempt(token),
    ordinal integer NOT NULL CHECK (ordinal > 0),
    decision jsonb NOT NULL,
    PRIMARY KEY (token, ordinal)
);
CREATE TABLE w5_pilot.commitment (
    token uuid PRIMARY KEY REFERENCES w5_pilot.attempt(token),
    payload bytea NOT NULL,
    digest bytea GENERATED ALWAYS AS (sha256(payload)) STORED,
    committed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Enrollment is append-only. After a successful claim every allowed ordinal
-- is occupied, so even a concurrent enrollment transaction cannot extend it.
CREATE FUNCTION w5_pilot.record_access(
    p_actor_role text, p_authority text, p_action text, p_suite text,
    p_edition text, p_object_digest bytea, p_destination text,
    p_purpose text, p_outcome text, p_details jsonb DEFAULT '{}'::jsonb
) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE previous bytea; next_sequence bigint; digest bytea; stamp timestamptz;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('w5_pilot.access_ledger', 0));
    SELECT l.record_digest INTO previous FROM w5_pilot.access_ledger l ORDER BY l.sequence DESC LIMIT 1;
    SELECT COALESCE(max(sequence), 0) + 1 INTO next_sequence FROM w5_pilot.access_ledger;
    stamp := clock_timestamp();
    digest := sha256(convert_to(jsonb_build_array(next_sequence, extract(epoch FROM stamp), session_user,
        p_actor_role, p_authority, p_action, p_suite, p_edition, encode(p_object_digest, 'hex'), p_destination,
        p_purpose, p_outcome, p_details, encode(previous, 'hex'))::text, 'UTF8'));
    INSERT INTO w5_pilot.access_ledger(sequence, recorded_at,
        actor, actor_role, authority, action, suite, edition, object_digest,
        destination, purpose, outcome, details, preceding_digest, record_digest
    ) VALUES (
        next_sequence, stamp, session_user, p_actor_role, p_authority, p_action, p_suite, p_edition,
        p_object_digest, p_destination, p_purpose, p_outcome, p_details,
        previous, digest
    );
    RETURN next_sequence;
END $$;

CREATE FUNCTION w5_pilot.check_new_slots() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM new_slots s JOIN w5_pilot.edition e USING (suite, edition)
               WHERE s.ordinal > e.grid_count) THEN RAISE EXCEPTION 'slot_outside_enrolled_grid'; END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER slots_within_enrollment AFTER INSERT ON w5_pilot.slot
REFERENCING NEW TABLE AS new_slots FOR EACH STATEMENT EXECUTE FUNCTION w5_pilot.check_new_slots();
CREATE FUNCTION w5_pilot.refuse_mutation() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN RAISE EXCEPTION 'immutable_custody_record'; END $$;
CREATE TRIGGER immutable_enrollment BEFORE UPDATE OR DELETE OR TRUNCATE ON w5_pilot.edition
FOR EACH STATEMENT EXECUTE FUNCTION w5_pilot.refuse_mutation();
CREATE TRIGGER immutable_roster BEFORE UPDATE OR DELETE OR TRUNCATE ON w5_pilot.slot
FOR EACH STATEMENT EXECUTE FUNCTION w5_pilot.refuse_mutation();
CREATE TRIGGER immutable_attempt BEFORE UPDATE OR DELETE OR TRUNCATE ON w5_pilot.attempt
FOR EACH STATEMENT EXECUTE FUNCTION w5_pilot.refuse_mutation();
CREATE TRIGGER immutable_journal BEFORE UPDATE OR DELETE OR TRUNCATE ON w5_pilot.prediction
FOR EACH STATEMENT EXECUTE FUNCTION w5_pilot.refuse_mutation();
CREATE TRIGGER immutable_commit BEFORE UPDATE OR DELETE OR TRUNCATE ON w5_pilot.commitment
FOR EACH STATEMENT EXECUTE FUNCTION w5_pilot.refuse_mutation();

CREATE FUNCTION w5_pilot.apply_claim(s text, e text, package text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE issued uuid;
BEGIN
    INSERT INTO w5_pilot.attempt(suite, edition)
    SELECT ed.suite, ed.edition FROM w5_pilot.edition ed
    WHERE ed.suite = s AND ed.edition = e AND package_sha256 = package AND publisher = session_user
      AND tstzrange(opens_at, closes_at, '[)') @> clock_timestamp()
      AND EXISTS (
          SELECT 1 FROM w5_pilot.slot slot WHERE slot.suite = s AND slot.edition = e
          HAVING count(*) = ed.grid_count AND max(slot.ordinal) = ed.grid_count AND
              sha256(convert_to(string_agg(octet_length(convert_to(slot.decision_id,'UTF8'))::text || ':' ||
                  slot.decision_id, '' ORDER BY slot.ordinal), 'UTF8')) = ed.grid_sha256
      )
    ON CONFLICT DO NOTHING RETURNING token INTO issued;
    IF issued IS NULL THEN RAISE EXCEPTION 'claim_unavailable'; END IF;
    RETURN issued;
END $$;

CREATE FUNCTION w5_pilot.fetch_public(t uuid) RETURNS bytea
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT e.public_partition FROM w5_pilot.edition e JOIN w5_pilot.attempt a USING (suite, edition)
    WHERE a.token = t AND a.claim_xid <> pg_current_xact_id() AND e.publisher = session_user
      AND tstzrange(e.opens_at, e.closes_at, '[)') @> clock_timestamp()
$$;

CREATE FUNCTION w5_pilot.apply_chunk(t uuid, first_slot integer, rows_json jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE a w5_pilot.attempt; inserted integer;
BEGIN
    SELECT attempt.* INTO STRICT a FROM w5_pilot.attempt attempt JOIN w5_pilot.edition ed USING (suite, edition)
    WHERE attempt.token = t AND attempt.claim_xid <> pg_current_xact_id() AND ed.publisher = session_user
      AND tstzrange(ed.opens_at, ed.closes_at, '[)') @> clock_timestamp();
    IF jsonb_array_length(rows_json) NOT BETWEEN 1 AND 128 THEN RAISE EXCEPTION 'invalid_chunk_size'; END IF;
    INSERT INTO w5_pilot.prediction(token, ordinal, decision)
    SELECT t, s.ordinal, g.decision FROM jsonb_array_elements(rows_json) WITH ORDINALITY g(decision, idx)
    JOIN w5_pilot.slot s ON s.suite = a.suite AND s.edition = a.edition AND s.ordinal = first_slot + g.idx - 1
    WHERE s.ordinal BETWEEN first_slot AND first_slot + jsonb_array_length(rows_json) - 1
      AND jsonb_typeof(g.decision->'id') = 'string' AND s.decision_id = g.decision->>'id' AND g.decision ? 'decision'
      AND g.decision = jsonb_build_object('id', g.decision->'id', 'decision', g.decision->'decision');
    GET DIAGNOSTICS inserted = ROW_COUNT;
    IF inserted <> jsonb_array_length(rows_json) THEN RAISE EXCEPTION 'prediction_grid_mismatch'; END IF;
END $$;

CREATE FUNCTION w5_pilot.apply_commit(t uuid) RETURNS bytea
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE s text; e text; predictions bytea; result bytea; expected_count bigint; observed_count bigint;
BEGIN
    SELECT a.suite, a.edition INTO STRICT s, e FROM w5_pilot.attempt a JOIN w5_pilot.edition ed USING (suite, edition)
    WHERE a.token = t AND a.claim_xid <> pg_current_xact_id() AND ed.publisher = session_user
      AND tstzrange(ed.opens_at, ed.closes_at, '[)') @> clock_timestamp();
    -- append_rows accepts only enrolled ordinals, and the journal key makes
    -- each ordinal unique. Equal cardinality therefore proves full coverage.
    SELECT count(*) INTO expected_count FROM w5_pilot.slot WHERE suite = s AND edition = e;
    SELECT count(*), convert_to(jsonb_agg(decision ORDER BY ordinal)::text, 'UTF8') INTO observed_count, predictions
    FROM w5_pilot.prediction WHERE token = t;
    IF observed_count = 0 OR observed_count <> expected_count THEN RAISE EXCEPTION 'prediction_grid_mismatch'; END IF;
    INSERT INTO w5_pilot.commitment(token, payload) VALUES (t, predictions) RETURNING digest INTO result;
    RETURN result;
END $$;

CREATE VIEW w5_pilot.scoring_input WITH (security_barrier=true) AS
SELECT e.suite, e.edition, e.package_sha256, c.payload, c.digest, e.sealed_partition
FROM w5_pilot.edition e JOIN w5_pilot.attempt a USING (suite, edition)
JOIN w5_pilot.commitment c USING (token) WHERE e.scorer = session_user
AND tstzrange(e.opens_at, e.closes_at, '[)') @> clock_timestamp();
-- Invocable only by the authority's transport login on its independent connection.
CREATE FUNCTION w5_pilot.record_operation(caller name, op text, s text, e text, receipt uuid, result text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    -- Applies through COMMIT of the remote statement, even with a weaker login default.
    PERFORM set_config('synchronous_commit', 'on', true);
    RETURN w5_pilot.record_access(
        CASE WHEN op = 'scoring_input' THEN 'scorer' ELSE 'publisher' END,
        'custody_sql', CASE op WHEN 'claim' THEN 'claim' WHEN 'append_rows' THEN 'append'
        WHEN 'commit_grid' THEN 'commit' WHEN 'public_input' THEN 'read' WHEN 'scoring_input' THEN 'read' END,
        CASE WHEN s IN ('P','U') THEN s END, e, NULL, caller::text, op, result,
        jsonb_build_object('study_login', caller, 'requested_suite', s, 'operation', op, 'receipt', receipt));
END $$;

CREATE FUNCTION w5_pilot.log_operation(op text, s text, e text, receipt uuid, result text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE recorded bigint;
BEGIN
    SELECT seq INTO STRICT recorded FROM w5_audit_transport.dblink('w5_audit_endpoint',
        format('SELECT w5_pilot.record_operation(%L,%L,%L,%L,%L,%L)', session_user, op, s, e, receipt, result)
    ) AS committed(seq bigint);
    IF recorded IS NULL THEN RAISE EXCEPTION 'audit_receipt_unavailable'; END IF;
END $$;

-- Only the public wrappers below can select the operation. Token-based calls
-- resolve the edition from custody metadata, never from a caller-supplied label.
CREATE FUNCTION w5_pilot.perform_operation(op text, s text, e text, package text, t uuid,
    first_slot integer, rows_json jsonb, commitment text)
RETURNS TABLE (value bytea, sealed bytea) LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE receipt uuid := gen_random_uuid();
BEGIN
    IF op IN ('public_input','append_rows','commit_grid') THEN
        SELECT a.suite, a.edition INTO s, e FROM w5_pilot.attempt a WHERE a.token = t;
    END IF;
    PERFORM w5_pilot.log_operation(op, s, e, receipt, 'attempted');
    BEGIN
        CASE op
            WHEN 'claim' THEN value := convert_to(w5_pilot.apply_claim(s,e,package)::text,'UTF8');
            WHEN 'public_input' THEN value := w5_pilot.fetch_public(t);
            WHEN 'append_rows' THEN
                PERFORM w5_pilot.apply_chunk(t,first_slot,rows_json);
                value := ''::bytea;
            WHEN 'commit_grid' THEN value := w5_pilot.apply_commit(t);
            WHEN 'scoring_input' THEN
                SELECT i.payload,i.sealed_partition INTO value,sealed FROM w5_pilot.scoring_input i
                WHERE i.suite = s AND i.edition = e AND i.package_sha256 = package AND i.digest = decode(commitment,'hex');
        END CASE;
    EXCEPTION WHEN OTHERS THEN
        PERFORM w5_pilot.log_operation(op, s, e, receipt, 'denied');
        RAISE;
    END;
    PERFORM w5_pilot.log_operation(op, s, e, receipt, CASE WHEN value IS NULL THEN 'denied' ELSE 'success' END);
    IF value IS NOT NULL THEN RETURN NEXT; END IF;
END $$;

CREATE FUNCTION w5_pilot.claim(s text,e text,package text) RETURNS uuid
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT convert_from(value,'UTF8')::uuid FROM w5_pilot.perform_operation('claim',s,e,package,NULL,NULL,NULL,NULL)
$$;
CREATE FUNCTION w5_pilot.public_input(t uuid) RETURNS bytea
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT value FROM w5_pilot.perform_operation('public_input',NULL,NULL,NULL,t,NULL,NULL,NULL)
$$;
CREATE FUNCTION w5_pilot.append_rows(t uuid,first_slot integer,rows_json jsonb) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT value FROM w5_pilot.perform_operation('append_rows',NULL,NULL,NULL,t,first_slot,rows_json,NULL)
$$;
CREATE FUNCTION w5_pilot.commit_grid(t uuid) RETURNS bytea
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT value FROM w5_pilot.perform_operation('commit_grid',NULL,NULL,NULL,t,NULL,NULL,NULL)
$$;
CREATE FUNCTION w5_pilot.read_scoring_input(s text,e text,package text,commitment text)
RETURNS TABLE(payload bytea,sealed_partition bytea)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT value,sealed FROM w5_pilot.perform_operation('scoring_input',s,e,package,NULL,NULL,NULL,commitment)
$$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA w5_pilot FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA w5_pilot FROM PUBLIC;
GRANT EXECUTE ON FUNCTION w5_pilot.claim(text,text,text), w5_pilot.public_input(uuid), w5_pilot.append_rows(uuid,integer,jsonb), w5_pilot.commit_grid(uuid) TO w5_publisher;
GRANT EXECUTE ON FUNCTION w5_pilot.record_access(text,text,text,text,text,bytea,text,text,text,jsonb) TO w5_ledger_writer;
GRANT EXECUTE ON FUNCTION w5_pilot.read_scoring_input(text,text,text,text) TO w5_scorer;
GRANT EXECUTE ON FUNCTION w5_pilot.record_operation(name,text,text,text,uuid,text) TO w5_operation_recorder;
GRANT SELECT ON w5_pilot.access_ledger TO w5_ledger_writer;

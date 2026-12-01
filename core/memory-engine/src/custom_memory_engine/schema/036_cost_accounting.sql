-- One row per measured attempt. Opaque keys correlate retries. A successful effect references its owning version.
CREATE TABLE cost_event (
  user_id text NOT NULL REFERENCES app_user (id) ON DELETE CASCADE,
  operation text NOT NULL CHECK (operation IN ('infer_facet','propose','verify','render','refute','schedule')
                                OR operation ~ '^[a-f0-9]{64}$'),
  operation_id bytea NOT NULL CHECK (octet_length(operation_id) = 32),
  idempotency_key bytea NOT NULL CHECK (octet_length(idempotency_key) = 32),
  profile bytea NOT NULL CHECK (octet_length(profile) = 32),
  provider bytea NOT NULL CHECK (octet_length(provider) = 32),
  model bytea NOT NULL CHECK (octet_length(model) = 32),
  configuration_id bytea NOT NULL CHECK (octet_length(configuration_id) = 32),
  attempt integer NOT NULL CHECK (attempt BETWEEN 1 AND 1000),
  outcome text NOT NULL CHECK (outcome IN ('success', 'failure')),
  input_tokens bigint CHECK (input_tokens >= 0),
  output_tokens bigint CHECK (output_tokens >= 0),
  embedding_tokens bigint CHECK (embedding_tokens >= 0),
  latency_ms numeric NOT NULL CHECK (latency_ms >= 0 AND latency_ms <= 1000000000),
  cost_usd numeric CHECK (cost_usd >= 0 AND cost_usd < 1000000000000),
  provenance_ref text CHECK (provenance_ref IS NULL OR outcome = 'success'),
  recorded_at timestamptz NOT NULL DEFAULT statement_timestamp(),
  PRIMARY KEY (user_id, operation, operation_id, idempotency_key, attempt),
  FOREIGN KEY (provenance_ref, user_id) REFERENCES memory_version (id, user_id) ON DELETE CASCADE
);
CREATE INDEX cost_event_report_idx ON cost_event (user_id, recorded_at DESC);
ALTER TABLE cost_event ENABLE ROW LEVEL SECURITY;
ALTER TABLE cost_event FORCE ROW LEVEL SECURITY;
CREATE POLICY cost_event_isolation ON cost_event
  USING (user_id = NULLIF(pg_catalog.current_setting('app.user_id', true), ''))
  WITH CHECK (user_id = NULLIF(pg_catalog.current_setting('app.user_id', true), ''));

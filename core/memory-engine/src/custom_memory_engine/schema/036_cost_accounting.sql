-- Migration 36: durable, content-free cognition cost accounting (C-027, #328).
-- One row is one provider attempt. Retries and failures remain measurable, while the idempotency key makes a
-- repeated completion harmless. Prompts, outputs, secrets, latent labels and memory content have no columns here.

CREATE TABLE cost_event (
  id                  text PRIMARY KEY CHECK (btrim(id) <> ''),
  user_id             text NOT NULL REFERENCES app_user (id) ON DELETE CASCADE,
  operation_id        text NOT NULL CHECK (btrim(operation_id) <> ''),
  idempotency_key     text NOT NULL CHECK (btrim(idempotency_key) <> ''),
  operation           text NOT NULL CHECK (btrim(operation) <> '' AND length(operation) <= 96),
  provider            text NOT NULL CHECK (btrim(provider) <> '' AND length(provider) <= 96),
  model               text NOT NULL CHECK (btrim(model) <> '' AND length(model) <= 192),
  configuration_id    text NOT NULL CHECK (btrim(configuration_id) <> '' AND length(configuration_id) <= 192),
  attempt             integer NOT NULL CHECK (attempt > 0 AND attempt <= 1000),
  outcome             text NOT NULL CHECK (outcome IN ('success', 'failure')),
  input_tokens       bigint NOT NULL CHECK (input_tokens >= 0),
  output_tokens      bigint NOT NULL CHECK (output_tokens >= 0),
  embedding_tokens   bigint NOT NULL CHECK (embedding_tokens >= 0),
  latency_ms         numeric(18, 3) NOT NULL CHECK (latency_ms >= 0 AND latency_ms < 1000000000),
  cost_usd           numeric(24, 12) NOT NULL CHECK (cost_usd >= 0),
  provenance_ref     text CHECK (provenance_ref IS NULL OR btrim(provenance_ref) <> ''),
  recorded_at        timestamptz NOT NULL DEFAULT pg_catalog.transaction_timestamp(),
  CONSTRAINT cost_event_operation_key UNIQUE (user_id, operation_id, idempotency_key),
  CONSTRAINT cost_event_provenance_kind CHECK (
    provenance_ref IS NULL OR length(provenance_ref) <= 192
  )
);

CREATE INDEX cost_event_report_idx ON cost_event (user_id, recorded_at);
CREATE INDEX cost_event_dimensions_idx ON cost_event (user_id, operation, model, configuration_id, recorded_at);

ALTER TABLE cost_event ENABLE ROW LEVEL SECURITY;
ALTER TABLE cost_event FORCE ROW LEVEL SECURITY;
CREATE POLICY cost_event_isolation ON cost_event
  USING (user_id = NULLIF(pg_catalog.current_setting('app.user_id', true), ''))
  WITH CHECK (user_id = NULLIF(pg_catalog.current_setting('app.user_id', true), ''));

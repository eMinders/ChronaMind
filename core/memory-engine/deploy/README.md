# Deployment (W3.6, V2-D117, V2-D119): host, worker, maintenance, database

See the [operations runbooks](OPERATIONS.md) for the HTTP consumer permission audit, Prometheus alerts,
Grafana dashboard, retention, restore drills, journal lag and LLM budget monitoring.

Four processes and one database. This file covers the operational processes a deployment of this engine runs; the
database is PostgreSQL 16 with `pgvector`, `btree_gist`, and `pg_trgm`, provisioned by migrations (see
`src/custom_memory_engine/schema/README.md`).

```
app (ChronaMind FastAPI, port 8000)
  └── HTTP POST /v1/call ──────────────► cme-host  (uvicorn, port 8100)   ← connection pool + limits + /metrics
                                              │
                                              ├── PostgreSQL 16 (pgvector, btree_gist, pg_trgm)
                                              │        ▲
   LLM provider (extraction, adjudication) ────┼────────┤
                                              │        │
                                        cme-worker ────┤   ← the slow lane; drives the `job` table
                                                       │
                                  cme-maintenance ─────┘   ← daily timer: expire, purge_working, rebuild_index
```

The host answers reads and fast writes; the worker does the slow writes (model extraction and `index_rebuild` jobs);
maintenance periodically expires stale abstractions, purges working episodes, and enqueues index rebuilds. None
imports the others — they coordinate exclusively through PostgreSQL.

`ResultStore` and `CostStore` are process-local memory in each host process. Their per-principal buckets and global
ceilings reset when that process restarts, and a second host replica has its own handles and cost window. A `cost`
report includes recent query and refine activity from the responding process. Its `cognition` field aggregates the
principal's retained W5 attempts in PostgreSQL across processes.

### Development reflection worker

Run one reflection from the engine directory with an authorized development principal and a PostgreSQL queue namespace (`V2-D07`, `V2-D144`).

```bash
uv run --env-file .env python scripts/run_reflection.py --principal alice --queue default < work.json
```

`CME_WORKER_USERS` must include the principal. `CME_DATABASE_URL`, `CME_RUNTIME_ROLE` and `CME_SCHEMA` select the
development engine. The optional `CME_COGNITION_PROFILE` names a deployment profile file. Semantic discovery also
uses the worker's configured extraction model and local embedding assets. Scheduling metadata lives in PostgreSQL
under `CME_COGNITION_SCHEMA` (default `cme_cognition`, via `CME_REFLECTION_DATABASE_URL` or `CME_DATABASE_URL`),
isolated from `CME_SCHEMA` (`V2-D07`), so multiple replicas share duplicate protection, leases (`FOR UPDATE SKIP LOCKED`),
and lifetime look budgets without any local SQLite file.

The JSON request includes `operation`, `anchor` (a readable artifact ID), `method_family`, and `blocks` in their
original order. Each completed development block has a 64-character SHA-256 `fingerprint` and a `failed` boolean.
The request carries public artifact references from an eligible development run. The calling process retains
custody of the original request for retries. PostgreSQL (`CME_COGNITION_SCHEMA`) stores only the request digest and
scheduling metadata.

| Operation | Additional inputs | Result |
| --- | --- | --- |
| `inference` | Registered `method` with `id`, `version`, `params_hash`, aware `window_start` and `window_end`. Optional `entity_names` and `{context,outcome}` `predicate`. | Proposes and blindly scores the bounded page. One lease submits one relation using the complete page as sources. Tier A can ground explicit conditional observations in distinct user turns. A paraphrase the engine cannot independently interpret stays a proposal. |
| `facet` | Registered `method`, facet `slot` and chronological `source_ids` including the anchor. | Submits the grounded facet through `infer`. |
| `watcher` | `association_id` from a public `link` receipt. The anchor is the affected artifact. | A validated notification can retire the owned inference, request confirmation, or identify an artifact for re-verification. |
| `verification` | Stored `method_family` and `predicate_key` from public `stats`. `split` carries support and held-out windows, context keys, split and control IDs, and separate support, held-out and control artifact ID lists. | Submits one reserved look through `verify`. Missing independent development evidence suppresses promotion. |

The JSON result carries `state` and, when applicable, `effect` and `artifact_id`. Re-submit the identical request after
`ready` or after an outstanding `leased` reservation expires. A `reverify` notification supplies the anchor for a
verification request when its independent evidence is available. The engine's `cost` report includes provider
attempts and retries, reported input and output tokens, and local work. Missing provider counters remain unknown.

## What each environment variable means

| variable | who needs it | what it does |
|---|---|---|
| `CME_DATABASE_URL` | host, worker, maintenance | owner-level DSN. The runtime role is dropped to per transaction (`security.tenant_scope`); the worker keeps the owner only for `REINDEX ... CONCURRENTLY`, which needs the index owner |
| `CME_RUNTIME_ROLE` | host, worker, maintenance, probe | the restricted, `NOBYPASSRLS` role every tenant statement runs as — including every slow-lane write, maintenance call, and the health probe's queue read (`V2-D106`) |
| `CME_SCHEMA` | host, worker, maintenance | the engine schema (default `cme_engine`) |
| `CME_PROFILE` | host | optional path (`.json`/`.toml`) or packaged profile name; binds profile source filtering (`V2-D69`), retention defaults, durable promotion (`V2-D70`), and `V2-D14` expiry overrides (`V2-D141`) |
| `CME_HOST_DEV_MODE` | host | set `1` only in local development; relaxes the startup requirement for persistent `CME_PROVENANCE_KEY` (`V2-D141`). Default `0` (production fail-fast) |
| `CME_PROVENANCE_KEY`, `CME_DELETION_RECEIPT_KEY` | host | ≥32-char process-wide keys; both required in non-dev mode (`V2-D141`, `T-10`). A random key per restart breaks opaque provenance handle stability and deletion receipt replay. Backed up separately from database dumps (`V2-D119`) |
| `CME_HOST_TOKENS` | host | JSON `{token: {principal, tier, admin, delegate}}`. Tokens are the *only* source of tier. `delegate: true` marks a service token (the FastAPI app's) that names the end user per request in the envelope's `principal`; it cannot be `admin` and can never act as a principal that owns a token (`V2-D120`). Never logged (the registry's repr shows a count) |
| `CME_HOST_HOST`, `CME_HOST_PORT` | host | bind host and port (default `127.0.0.1:8100`) |
| `CME_HOST_MAX_BODY_BYTES` | host | maximum request body bytes enforced before JSON parsing (default `1048576`) |
| `CME_HOST_POOL_MIN`, `CME_HOST_POOL_MAX` | host | psycopg async pool bounds (default `1`..`8`) |
| `CME_HOST_RATE_LIMIT_RPS`, `CME_HOST_RATE_LIMIT_BURST` | host | per-principal token-bucket rate limiter (`0.0` disables by default and emits a startup warning in non-dev mode; production deployments should set an explicit positive `CME_HOST_RATE_LIMIT_RPS`, e.g. `20.0`, with burst default `20`; `V2-D117`, `V2-D141`) |
| `CME_HOST_MAX_INFLIGHT`, `CME_HOST_PER_PRINCIPAL_MAX_INFLIGHT`, `CME_HOST_INFLIGHT_TIMEOUT_SECONDS` | host | global & per-principal in-flight semaphores (`pool_max >= max_inflight + 1` enforced at startup so `/healthz` and `/metrics` always retain a connection; per-principal defaults to `max(1, max_inflight - 1)` when unset so one caller cannot starve another; timeout default `0.05`s, returning `429 resource_limit`) |
| `CME_HOST_API_DEPRECATION`, `CME_HOST_API_SUNSET` | host | optional ISO-8601 timestamps announcing the current wire major version's deprecation window on `POST /v1/call` via RFC 9745 `Deprecation` and RFC 8594 `Sunset` headers (`V2-D17`). When only one is set the other is derived from the 90-day minimum window; a reversed window, a window shorter than 90 days, or a malformed timestamp refuses startup (`validation_error`) |
| `CME_TAU_CONFIDENCE`, `CME_TAU_COVERAGE` | host | soundness admission defaults (`0.90` and `0.60`, `V2-D30`) |
| `CME_ENQUEUE_SLOW_LANE` | host | set `1` to automatically enqueue a slow-lane `semantic_extraction` job on user turns (`ingest_turn` and turn-backed `ingest_episode`, default `0`) |
| `CME_WORKER_USERS` | worker, maintenance, probe | comma-separated principals served (explicit list required; wildcard `*` is rejected because `job` and `app_user` enforce RLS) |
| `CME_LLM_REQUIRE_EXACT_MODEL` | worker | Set `1` when the deployment requires pinned model identities. A missing or different returned identity refuses the model output. Default `0` permits provider aliases. |
| `CME_LLM_BASE_URL`, `CME_LLM_API_KEY`, `CME_LLM_PROTOCOL` | worker | the provider (credential from env file only) and wire protocol: Claude on `/v1/messages`, GPT on `/v1/chat/completions` |
| `CME_LLM_DAILY_TOKENS`, `CME_LLM_DAILY_USD` | worker | optional rolling 24-hour ceilings applied separately to each tenant; blank disables, zero blocks. Configure all replicas consistently. Insufficient headroom or incomplete measurements dead-letter the job with `resource_limit`; ingestion continues. |
| `CME_LLM_USD_PER_MILLION` | worker | positive USD rate per million tokens, required for the USD ceiling. Use the highest input/output rate across deployed models. Set this before enabling USD limits so the preceding 24 hours are priced. See `V2-D143` for assumptions. |
| `CME_EXTRACTOR_PROMPT_VERSION` | worker | defaults to `extract-v3`. Set `extract-v4` for the v4 prompt, `extract-v5` for the effective-now and qualification instructions, or enable `CME_CONTEXTUAL_PREFERENCE_EXTRACTION=1` for `extract-v6-contextual-preference`. Legacy `extract-v4-anchored` was retired and fails fast with a migration diagnostic. The worker records the model and selected version on extracted claims. |
| `CME_EXTRACTOR_MODEL`, `CME_ADJUDICATOR_MODEL`, `CME_ENTITY_ADJUDICATOR_MODEL` | worker | measured selection per capability (`reports/model_selection/README.md`); entity adjudicator falls back to relation adjudicator when unset |
| `CME_CONTEXTUAL_PREFERENCE_EXTRACTION` | worker | Set `1` to select `extract-v6-contextual-preference`. One extraction request includes up to three current, same-scope speaker preferences. The model can link a literal new default to an offered version. The worker checks that exact version again before writing. Defaults to `0`. |
| `CME_SELF_PREFERENCE_RECALL` | worker | Set `1` to include current in-scope speaker preferences in the bounded shortlist when relation adjudication is enabled. Default `0` uses the similarity-based shortlist. |
| `CME_ADJUDICATE` | worker | `0` disables both adjudicators; default on |
| `CME_WORKER_IDLE_POLL` | worker | seconds between polls when idle (default `5`); also the cadence at which expired leases are returned |
| `CME_WORKER_CONCURRENCY` | worker | maximum concurrent tenant jobs executed in parallel against the async pool (default `2`, `V2-D144`) |
| `CME_WORKER_POOL_MIN`, `CME_WORKER_POOL_MAX` | worker | async connection pool bounds (defaults `1` and `max(pool_min, concurrency + 1)` to reserve probe capacity) |
| `CME_WORKER_RECONNECT_INITIAL_SECONDS`, `CME_WORKER_RECONNECT_MAX_SECONDS` | worker | exponential backoff bounds for automatic database reconnect recovery (defaults `0.5`s..`30`s) |
| `CME_WORKER_HOST`, `CME_WORKER_PORT` | worker | HTTP `/healthz` and `/metrics` bind address (default `127.0.0.1:8101`; set `CME_WORKER_PORT=0` to disable) |
| `CME_REFLECTION_DATABASE_URL`, `CME_COGNITION_SCHEMA` | reflection | PostgreSQL DSN (defaults to `CME_DATABASE_URL`) and isolated schema (default `cme_cognition`) for `ReflectionQueue` (`V2-D07`, `V2-D144`) |
| `CME_MAINTENANCE_INTERVAL_SECONDS` | maintenance | loop interval in seconds when `run_maintenance.py` runs without `--once` (default `86400`) |
| `CME_MAINTENANCE_INDEXES` | maintenance | comma-separated logical indexes to enqueue (`fts,vector,closure_hash`) |
| `CME_MAINTENANCE_PROFILE` | maintenance | optional profile path (`.json`/`.toml`) or packaged profile name overriding `CME_PROFILE` / default `V2-D14` expiry windows (falls back to `CME_PROFILE` when unset) |
| `CME_RERANKER_ASSET`, `CME_RERANKER_DIR`, `CME_RERANKER_FLOOR` | host | relevance judge (`V2-D104`): `bge-reranker-v2-m3`, or unset to return the fused page unjudged (default floor `-8.8`) |
| `CME_EMBEDDING_PROVIDER` | host, worker | `onnx` (default) or `gemini`. Use the same provider, model and dimensions for reads and writes. Gemini sends document and query text to Google. |
| `CME_GEMINI_API_KEY` | host, worker | Google API key required for `gemini`. Supply it through the deployment secret environment. |
| `CME_EMBEDDING_MODEL`, `CME_EMBEDDING_DIMENSIONS` | host, worker | Gemini model ID (default `gemini-embedding-2`) and requested vector width (default `1024`). Startup checks the pgvector slot. Each response must have the configured width and unit L2 norm within `1e-5`. |
| `CME_EMBEDDING_ASSET`, `CME_EMBEDDING_DIR` | host, worker | local model for `onnx`. An unset asset selects lexical-only retrieval. |
| `CME_MODEL_CACHE` | compose | optional host directory mounted read-only at `/models` in `deploy/compose.worker.yaml` (default `../.model-cache`) |

Secrets live in `/etc/chronamind/worker.env` (mode `0600`, owned by `chronamind`) and in the host's equivalent. They
are never in units, never in container images, and never in the repository — `.env`, `.env.*`, and `.model-cache/` are
excluded by both `.gitignore` and `.dockerignore`.

## Transport rate limits, concurrency, and metrics (`V2-D117`, `V2-D119`)

- **Rate limiting and in-flight isolation (`host/limits.py`)**: Every `/v1/call` passes a per-principal token bucket
  (`CME_HOST_RATE_LIMIT_RPS` / `CME_HOST_RATE_LIMIT_BURST`) and bounded semaphore acquisition
  (`CME_HOST_MAX_INFLIGHT` / `CME_HOST_PER_PRINCIPAL_MAX_INFLIGHT`). Excess requests fail fast with HTTP `429`
  (`{"error": {"code": "resource_limit", ...}}`) with static codes only and zero caller content. Startup refuses any
  configuration where `pool_max < max_inflight + 1`, requires persistent `CME_PROVENANCE_KEY` and
  `CME_DELETION_RECEIPT_KEY` in non-dev mode (`CME_HOST_DEV_MODE=0`), and logs a warning if
  `CME_HOST_RATE_LIMIT_RPS=0.0` outside dev mode (`V2-D141`). Production deployments should configure an explicit
  positive `CME_HOST_RATE_LIMIT_RPS` sized for expected per-principal traffic.
- **Prometheus `/metrics` (`host/metrics.py`, `worker/probe.py`, `V2-D144`)**: Dependency-free Prometheus v0.0.4
  exposition on `GET /metrics` (unauthenticated like `/healthz`; host binds `127.0.0.1:8100` and worker binds
  `127.0.0.1:8101` by default, both bypassing request/job concurrency via reserved pool capacity). Host metrics cover
  `cme_host_calls_total`, `cme_host_call_duration_seconds`, `cme_host_rate_limited_total`, `cme_queue_depth`,
  `cme_queue_dead_letters_total`, `cme_queue_dead_letter_ratio`, `cme_erasure_journal_lag_seconds`,
  `cme_erasure_journal_unexported_deletions`, `cme_maintenance_healthy`, `cme_maintenance_failed_tenants`, and
  `cme_degradations_total` — all read under the non-`BYPASSRLS` runtime role from migration 41's content-free
  aggregate tables (`T-45`, `T-48`). Worker metrics add `cme_worker_jobs_total`, `cme_worker_inflight_jobs`,
  `cme_worker_db_connected`, `cme_worker_db_reconnects_total`, and `cme_worker_queue_due`.
  Tenant identifiers, tokens, paths, queries, and memory content are strictly forbidden in all metric labels.
  `prometheus/prometheus.yml` scrapes `core/memory-engine` and `grafana/dashboards/json/cme_operations.json` plots
  these series.

## Upgrading an existing deployment in place

Stop the host, worker, maintenance jobs and journal timer. From `core/memory-engine/`, set `RL_DATABASE_URL` to the
schema owner's connection and use the deployment's existing `CME_RUNTIME_ROLE` and schema name. Run these commands
for each upgrade that adds a relation. The migration creates the tables and the provisioning command reapplies and
verifies the runtime grants, including `SELECT` and `INSERT` on all three migration 33 tables.

```bash
python -m custom_memory_engine.schema.migrate apply --schema cme_engine
python scripts/provision_role.py --schema cme_engine --role "$CME_RUNTIME_ROLE"
python -m custom_memory_engine.schema.migrate status --schema cme_engine
```

Pass `--login-role` to provisioning if the host login also needs membership in `CME_RUNTIME_ROLE`. An unsafe existing
role causes provisioning to roll back. Check the configured role name and correct its attributes or excess privileges
before retrying. Confirm `state == 'applied'` and `version == migrate.VERSION` (34 in this release). When upgrading
from 32, also grant the journal exporter `SELECT` on `cme_engine.erasure_marker` as described in restore step 5.
Migrations 33 and 34 leave the upgraded database awaiting reconciliation. For an intact in-place upgrade, follow the
replay procedure below with `--restored-mode in-place`. If there is no journal to replay, the operator can explicitly
record `replay --mark-reconciled --restored-mode in-place`. Restart the services and timer after reconciliation succeeds.

## Running the worker and maintenance scheduler

**systemd** — `deploy/cme-worker.service`, `deploy/cme-maintenance.service`, `deploy/cme-maintenance.timer`. Install:

```bash
sudo install -m 0644 deploy/cme-worker.service deploy/cme-maintenance.service deploy/cme-maintenance.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cme-worker cme-maintenance.timer
journalctl -u cme-worker -f          # structured JSON: one line per tick, one per failure
sudo systemctl stop cme-worker       # SIGTERM: finish the job in flight, then exit
```

Note on systemd hardening: `cme-worker.service` mounts `.model-cache` read-only (`ReadOnlyPaths=`), runs with
`ProtectSystem=strict`, `NoNewPrivileges=true`, and `PrivateTmp=true`, and deliberately avoids `ExecStartPost` health
checks so a temporarily degraded backlog does not cause systemd to kill-loop a healthy worker. Monitor health out of
band via `scripts/worker_healthcheck.py`.

**Docker** — `deploy/Dockerfile.worker` and `deploy/compose.worker.yaml`:

```bash
docker compose -f deploy/compose.worker.yaml --env-file /etc/chronamind/worker.env up -d
docker compose -f deploy/compose.worker.yaml ps      # `healthy` is the queue-based probe, not a PID
```

The worker container image pins both `python:3.12.16-slim-bookworm` and `uv` by immutable SHA-256 digest, installs
runtime extras with `uv sync --frozen --no-default-groups --extra host --extra embeddings`, keeps `/app/src`,
`/app/scripts`, and `/app/.venv` owned by `root:root` read-only, and runs as unprivileged `chronamind` (uid `10001`).

**What is executed in CI vs. verified locally / out-of-band.**
- **Executed in CI (`deploy-smoke` job in `.github/workflows/custom-memory-engine.yaml`, `#253`):** `deploy/ci_smoke.sh`,
  which is also the local command (`CME_TEST_DATABASE_URL=postgresql://… bash deploy/ci_smoke.sh` from
  `core/memory-engine/`; it needs Docker with the compose plugin, `systemd-analyze`, and an owner-level URL):
  1. `scripts/verify_deploy_artifacts.py --require-systemd`: `systemd-analyze verify` on `cme-worker.service`,
     `cme-maintenance.service` and `cme-maintenance.timer` (non-zero on any unit error), plus the check that every
     `CME_*` variable a unit, the compose file or the Dockerfile names is in `.env.example` and in this file.
     `systemd-analyze verify` refuses an `ExecStart` binary that does not exist, so the units are verified against a
     staged `--root` holding `/opt/chronamind/core/memory-engine/.venv/bin/python` and `/etc/chronamind/worker.env`
     at exactly the paths the units name; the units themselves are copied unchanged.
  2. `docker build -f deploy/Dockerfile.worker` from `core/memory-engine/`.
  3. Image inspection: `Config.User` is `chronamind` and `id -u` in the image is `10001`; no secret-named variable in
     `Config.Env` or in any layer's history; `/app` holds only `.venv`, `scripts`, `src`; no `.env`, `.env.*`,
     `.model-cache`, `.git`, `PLAN` anywhere on the image filesystem, no tests, no host bytecode, an empty `/models`;
     code and venv not writable by the runtime user. A derived image that breaks each rule must fail the same
     inspection (the control).
  4. A throwaway schema migrated by `python -m custom_memory_engine.schema.migrate apply` and its role provisioned by
     `scripts/provision_role.py`; both are dropped when the script exits.
  5. The image against that database (host network, read-only root, `/tmp` tmpfs): the worker starts and serves eight
     idle polls with no failed tick; `scripts/worker_healthcheck.py` exits `0` on the empty queue and `2` on an
     unreachable database (the control); `docker stop` (`SIGTERM`) exits `0` after `slow_lane_stopped`; and each of
     `CME_DATABASE_URL`, `CME_RUNTIME_ROLE`, `CME_WORKER_USERS`, `CME_LLM_BASE_URL`, `CME_LLM_API_KEY`,
     `CME_EXTRACTOR_MODEL` missing exits `2` with `<name>_required` on stderr and no configured value.
  6. `docker compose -f deploy/compose.worker.yaml` builds through the file's own `build:`, then `up -d` and polls until
     the file's healthcheck reports `healthy`. A one-file override sets only the image tag and `network_mode: host`
     (so the container reaches the test database on `localhost`); healthcheck, `read_only`, `tmpfs`, `env_file`,
     interpolated variables, the `/models` volume and the grace period are the shipped file's.
- **Executed in CI (`verify` job):**
  - `tests/test_deploy_artifacts.py` runs `scripts/verify_deploy_artifacts.py` (cross-checks every `CME_*` env var across systemd units, compose, `.env.example`, and this document; inspects `Dockerfile.worker` and `.dockerignore`; and runs `systemd-analyze verify` against a staged `--root` on Linux hosts) plus mutation tests proving bogus `ExecStart` and unknown `CME_*` env vars fail loudly.
  - `tests/integration/test_worker_process_db.py` runs `scripts/run_worker.py` as a child process against PostgreSQL with `SIGTERM`, mid-call `SIGTERM`, `SIGKILL` lease recovery, and missing-env exit-2 assertions.
  - `tests/integration/test_slow_lane_concurrency_db.py` verifies `FOR UPDATE SKIP LOCKED`, concurrent `claim_one` / `recover_stale`, zombie worker lease fencing, and dead-lettering after `MAX_ATTEMPTS`.
  - `tests/integration/test_maintenance_scheduler_db.py` exercises `worker/maintenance.py` and `scripts/run_maintenance.py` (`--once`, `--dry-run`) against PostgreSQL.
  - `tests/integration/test_backup_restore_db.py` executes `scripts/rehearse_restore.py` (`pg_dump` / `pg_restore` round-trip, `BYPASSRLS` check, `public` extensions, role re-provisioning, pre-deletion resurrection) and the erasure-journal replay (`V2-D122`: export, a stale export
    that cannot shrink the journal, a wrong key refused, replay, a leak scan before and after, idempotence) against
    PostgreSQL.
  - `tests/integration/test_host_e2e_db.py` drives real HTTP requests over uvicorn for auth, rate/concurrency `429` isolation, and Prometheus `/metrics`.
- **Not executed in CI:**
  - systemd itself: no unit is started under a live PID 1, so `User=`, `EnvironmentFile=`, the sandboxing directives,
    `Restart=always` and the timer's schedule are checked by `systemd-analyze verify`, never run. The process contract
    the unit relies on (`SIGTERM` exit 0, `SIGKILL` lease recovery on restart, exit 2) is run by
    `test_worker_process_db.py` outside systemd.
  - A model call from the image: the smoke queue stays empty and `CME_LLM_BASE_URL` is never dialled. The model path is
    run with a stub provider in `test_worker_process_db.py`, outside the image.
  - The embedding model in the image: `CME_EMBEDDING_ASSET` is unset (lexical-only), so the ONNX runtime and a mounted
    `/models` cache with real weights are not loaded in CI.
  - The compose file's default networking: CI runs it with `network_mode: host`; reaching a database over a bridge
    network or another host is the deployment's configuration and is not exercised.
  - `cme-maintenance` (`scripts/run_maintenance.py`) in a container: it has no image of its own; it runs under
    systemd only, and as a process in `test_maintenance_scheduler_db.py`.

## Backup and restore policy (`A-014`, `V2-D119`, `V2-D122`)

Every PostgreSQL table in `cme_engine` enforces `FORCE ROW LEVEL SECURITY` (`app.user_id`), and signatures/receipts
depend on process-wide HMAC keys outside the database. Therefore:

1. **Back up with a `BYPASSRLS` (or `SUPERUSER`) role.** A dump taken by a regular or restricted role without
   `BYPASSRLS` either fails on forced RLS or silently omits tenant rows. Always verify the dump role's `rolbypassrls` /
   `rolsuper` attribute before dumping (`scripts/rehearse_restore.py` enforces this).
2. **Back up secrets separately from database dumps.** Store `CME_PROVENANCE_KEY`, `CME_DELETION_RECEIPT_KEY`, and
   `CME_HOST_TOKENS` in your secret manager / encrypted host backup (`/etc/chronamind/*.env`). They are never stored in
   PostgreSQL; restoring a database without the matching keys breaks signature and deletion-receipt verification.
3. **Bootstrap `public` extensions before restoring the schema.** Schema-scoped dumps (`--schema=cme_engine`) do not
   carry `public` extensions. Before running `pg_restore`, ensure `vector`, `btree_gist`, and `pg_trgm` exist in
   `public` (`CREATE EXTENSION IF NOT EXISTS ... WITH SCHEMA public`).
4. **Re-provision the runtime role and verify the catalog post-restore.** A dump that predates migration 31 and
   carries `verification` rows is restored *at its own version* first, then migrated (migration 31's `ADD COLUMN …
   DEFAULT` stamps the legacy `unpinned_pre_migration` value without an INSERT, so no trigger sees it). Restoring such
   rows as data into an already-migrated schema is refused by
   `trg_verification_pinning_status_is_not_caller_settable` — that trigger exists because the value skips `I11`'s
   artifact check, and `pg_restore --disable-triggers` (superuser) is the escape hatch if that path is ever needed. Roles are cluster-wide and not included in a
   schema dump. Restore a `--schema=cme_engine` dump with `pg_restore --no-owner --no-acl --exit-on-error` (omit
   `--schema=` on `pg_restore` so `CREATE SCHEMA` and `COMMENT ON SCHEMA` are restored), confirm the `cme_engine`
   schema comment carries `OWNER_MARKER`, then run the migration, provisioning and status commands in the upgrade
   section above. Verify `state == 'applied'`, `version == migrate.VERSION`, and matching
   `_cme_schema_migrations` checksums and catalog fingerprint. Use the actual restore mode in step 5.
5. **Deletions survive an older backup: the erasure journal (`V2-D122`).** A backup taken before a deletion still
   holds the deleted rows, and restoring it rolls back the `deletion_request` rows too. So the deletion log is copied
   *out of the database*: `cme-erasure-journal.timer` runs `scripts/erasure_journal.py export` every five minutes,
   merging every completed request (content-free: user id, scope, HMAC digest of the target, epoch) into
   `/var/lib/chronamind-journal/erasure-journal.jsonl`. The merge never drops an entry, so an export from a restored, older
   database cannot shrink it, and an exclusive lock keeps two exports from interleaving. It runs as its own transient
user (`DynamicUser=yes`, never the worker's `chronamind`) from `/etc/chronamind/journal.env`, which is `root:root`
`0600` (systemd reads it as root; the worker can neither read it nor the journal process's environment):
   - `CME_JOURNAL_DATABASE_URL`: a dedicated `BYPASSRLS` role with the limited grants below
     (`CREATE ROLE cme_journal LOGIN BYPASSRLS; GRANT USAGE ON SCHEMA cme_engine TO cme_journal;
     GRANT SELECT ON cme_engine.deletion_request TO cme_journal;`). Without `BYPASSRLS` it would read zero rows under
     forced RLS, so the export refuses (`journal_export_requires_bypassrls`);
   - `CME_DELETION_RECEIPT_KEY`: only a one-way key check is written, so a replay under another key is refused.
     The role also reads `cme_engine.erasure_marker` (what each deletion erased besides its target, `V2-D125`), so
     export needs `GRANT SELECT ON cme_engine.erasure_marker TO cme_journal;` as well, plus
     `GRANT SELECT, INSERT, UPDATE ON cme_engine.erasure_journal_status TO cme_journal;` so each export records its
     checkpoint for `T-48` lag telemetry (`V2-D144`).

   The host and worker read `cme_engine.restore_reconciliation` after `SET LOCAL ROLE` to `CME_RUNTIME_ROLE`.
   `erasure_runtime_grant_missing` means the runtime role needs its migration 33 grants reapplied with
   `scripts/provision_role.py`. A live `delete` reports `forbidden` with the same detail. Once the grants are in
   place, `restore_not_reconciled` at host startup means the database still needs journal reconciliation.

   **Ship the journal off-host** with every backup and continuously (it is small and holds no content); the database
   cannot protect a copy of its own history.

   **Restore procedure.** Every step matters; four of them used to be implicit. Pair every backup with a journal copy whose `exported_at` is at least the backup's start time -- that header is the instant the export *read* the database, not when it wrote the file, so it is a lower bound on what the copy contains. The shipped timer runs every 5 minutes, and the deployment's off-host shipping target is 5 minutes, so the stated exposure window is **10 minutes**. A longer shipping delay extends that window and must be corrected before restoring.

   ```bash
   # 1. stop the host and the worker, and ALWAYS stop the timer: with `Persistent=true` it fires at boot and would
   #    export from the restored database before the replay, writing a journal that only knows the restored history
   systemctl stop cme-worker.service cme-erasure-journal.timer
   # 2. one last export, as the unit (never by hand as root: a root-owned file would make the next timer run fail)
   systemctl start cme-erasure-journal.service
   # 3. ship that file off-host, then restore the backup (steps 3-4 above)
   # 4. put the off-host journal back where the unit expects it, and CHECK IT: `entries` in the header is the count,
   #    and a replay refuses a file whose count does not match (`journal_truncated`)
   install -o root -g root -m 0600 /path/to/off-host/erasure-journal.jsonl /var/lib/chronamind-journal/
   head -1 /var/lib/chronamind-journal/erasure-journal.jsonl
   # 5. replay before ANY worker runs; the timestamp is the backup's start/recovery point and the mode is the
   #    restore you actually did -- logical (a pg_restore of a schema dump), data-only (a row-level load into the
   #    existing schema), physical (a base backup, or a restore to a point in time) or in-place (no restore)
   CME_DATABASE_URL=... CME_RUNTIME_ROLE=... CME_DELETION_RECEIPT_KEY=... \
       python scripts/erasure_journal.py replay \
       --restored-from-backup-at 2026-11-26T00:00:00+00:00 --restored-mode logical \
       --journal /var/lib/chronamind-journal/erasure-journal.jsonl
   ```

   The replay re-applies, per user in epoch order and through the engine's own deletion path under the restricted
   role, every journalled request the restored database lacks, keeping the original request ids; a second run does
   nothing. It **exits non-zero** when the journal recovery point is older than the backup (`journal_older_than_backup`),
   when anything is unresolved (`unresolved_entries_remain`) or a user's restored history contradicts the journal
   (`divergent_users_remain`), and a missing journal file is `journal_missing` rather than a success with zero entries.
   The refusal names only the journal and backup timestamps. The JSON report includes `recorded_unresolved`,
   `journal_newest_epochs`, and `restored_newest_epochs` so requests re-applied against a database that never held
   their targets are not presented as a clean restore. Do not start the worker on a non-zero exit: an unresolved entry
   is indistinguishable from a wrong deletion key, and it is also the one case where a turn the backup still holds
   could re-derive the deleted claim. `--accept-unresolved` says, per run, that those targets really were memories the
   backup never held.

   **What to do when it refuses with `journal_older_than_backup`.** Put back the *newest* off-host copy you hold --
   one whose `exported_at` is at or after the backup's start -- and replay that copy: the refusal means your copy was
   made before the backup, so the journal cannot hold the deletions made after the backup begins, and those are exactly
   the ones a restore brings back. `--accept-unresolved` does not clear it, because the check runs before any entry is
   considered. If no copy that new survives, that window cannot be recovered from either artefact, and the only
   remaining path is `--mark-reconciled`, which replays nothing: reach for it only as an explicit, recorded acceptance
   that those deletions are lost (`T-48`), never as a routine step.

   Then `scripts/run_maintenance.py --once` so retention (`expire`, `purge_working`) catches up, and only then:

   ```bash
   systemctl start cme-erasure-journal.timer cme-worker.service   # the journal stops recording until you do this
   ```

   **What the journal carries besides the target** (`V2-D125`). A target is not the whole effect of a deletion, so each
   request records the writes whose results it erased as keyed digests with their result ids. `memory` and `topic`
   also record keyed digests of their evidence turns. An `all` replay takes every turn of the user directly from the
   restored database, including turns with queued jobs. Older format-2 files work as they are. The next export keeps
   the first-seen entry when the database omits all its legacy `all` turn markers and every write still matches.

   Replay applies the following rules.

   - Erase every selected turn the restored database still holds, with its jobs — including for a request whose target
     the backup never held, which is exactly the case where nothing else would;
   - Flag a selected turn that survives (turns are retained, or a later version cites it) so no extraction ever runs on
     it again;
   - Answer a client's resend under an erased idempotency key with the erased result instead of writing the claim
     again (the app resends its whole conversation every turn).

   **Upgrading to migration 33, or restoring at all.** A migration never records the identity itself: a dump taken
   before 33 is restored *at its own version and then migrated*, so a self-stamping migration would mark a restored copy
   as reconciled with no replay. A fresh install -- and a `reset`, which drops every row -- is stamped by the runner,
   because what it leaves is a schema created from nothing; everything else needs one of these, and until then the
   worker claims nothing and the host does not start:

   ```bash
   # the normal case: replay (a no-op on an intact database, and it exits 0); --restored-mode names the restore
   python scripts/erasure_journal.py replay --restored-from-backup-at <backup-start-iso8601> --restored-mode logical --journal /var/lib/chronamind-journal/erasure-journal.jsonl
   # In-place upgrade with no journal to replay. This assertion needs no journal file or CME_DELETION_RECEIPT_KEY.
   python scripts/erasure_journal.py replay --mark-reconciled --restored-mode in-place
   ```

   `--restored-mode` is required (`restored_mode_required`, exit `2`), on both commands: the reconciliation records
   which restore it follows (`restored_mode`, with `reconciled_by`), so a database can be audited for *how* it came to
   be served. `T-49`.

   Both the worker and the host **refuse a database the journal has not been replayed into**
   (`restore_not_reconciled`): `restore_reconciliation` records the identity of the database the last successful replay
   touched, and a `pg_restore` re-creates that table, so the restored copy no longer matches its own row. The worker
   answers `unreconciled` and rolls back its claim. A probe error also rolls back the attempt. The host refuses to start. Only a replay that exits
   `0` records the new identity — including `--accept-unresolved`, which says the missing targets really were memories
   the backup never held.

   **A restore that keeps the relation is still refused** (`T-49`, `V2-D128`). The identity is no longer the relation
   OID alone: migration 34 also records the transaction the identity row itself came from, the number of other rows the
   table held when it was written, and the cluster timeline. A **data-only** load is refused because a `COPY` gives
   every loaded row the restoring transaction's id, not the one the row records; a **physical (PITR)** restore is
   refused because recovery to a point in time ends on a new timeline (and a cluster still in recovery reports none).
   A clone of a reconciled database stays reconciled, because `CREATE DATABASE ... TEMPLATE` copies those rows as they
   are. Measured on real PostgreSQL for the data-only path
   (`tests/integration/test_restore_identity_witness_db.py`); the PITR promotion itself is stated as
   unmeasured here, with the predicate it turns on asserted.

   **What it does not cover.** A deletion made after both the backup and the newest journal copy is outside the pair's
   recovery point and cannot be reconstructed. The pairing check catches a journal older than the backup, while two
   artefacts that are both older than a deletion have no surviving timestamp for the deletion. A journal lost together
   with the database (`V2-D122`). A *data-only* dump that omits `restore_reconciliation` itself changes nothing the
   identity reads, so it is caught by nothing but this procedure: replay after **any** restore regardless, and say
   which restore it was with `--restored-mode`, which the reconciliation records. And the markers share the journal's
   recovery point: a deletion whose journal copy was lost takes with it the record of the turns it erased.

Run a full local restore rehearsal at any time with:

```bash
uv run --env-file .env python scripts/rehearse_restore.py --source-dsn "$CME_TEST_DATABASE_URL"
```

## Failure behaviour, stated

| what happens | what the engine does |
|---|---|
| caller exceeds `CME_HOST_RATE_LIMIT_RPS` or `CME_HOST_MAX_INFLIGHT` | host fails fast with HTTP `429` (`resource_limit`), static error code only; `/healthz` and `/metrics` still succeed via reserved pool connection |
| the model returns 500 or times out | tenacity retries with exponential backoff; if it still fails, the job is re-queued with backoff at once (fenced on `status='running' AND attempts=%s`) |
| the extractor receives a durable HTTP refusal such as 402 | the job goes straight to `dead_letter`. The `slow_lane_job_failed` event includes the status code, e.g. `model_http_402`. |
| the model returns malformed extraction JSON | the job backs off within the usual attempt budget. A valid empty `claims` list completes the job. |
| the model is down for the whole attempt budget | the job is `dead_letter` after `MAX_ATTEMPTS` (3), visible in `job` and `cme_queue_dead_letters_total`, and never retried silently |
| the worker is killed mid-extraction | the lease expires; `recover_stale` (`FOR UPDATE SKIP LOCKED`) returns jobs below `MAX_ATTEMPTS` to `queued` and dead-letters jobs at/above `MAX_ATTEMPTS`; stale zombie completions cannot overwrite newer attempts |
| the turn a job names was deleted | the read under the tenant's role finds nothing; the job fails, backs off and is dead-lettered after `MAX_ATTEMPTS` |
| the embedding model or judge fails on the host | reads degrade to lexical arms / unjudged fused order, report exact `arms`/`judgement`, and increment `cme_degradations_total` |
| the database is unreachable | the host answers `internal_error` (`500`, no content), `/healthz` answers `503`, the worker's probe exits `2`, and restart policies apply |

## What is *not* here

- **No load balancer config, TLS, or auth proxy.** The host binds `127.0.0.1` by default and authenticates bearer
  tokens itself; putting it behind TLS is the deployment's job.
- **No automatic replay on restore.** `scripts/erasure_journal.py replay` is a step of the restore procedure above; what
  the database does by itself is *refuse* a copy it can tell is not the one the journal was replayed into (`T-46`,
  `T-49`), and the operator's replay is what makes it usable again.

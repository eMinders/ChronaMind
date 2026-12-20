# Memory engine operations (V2-D07, D93, D119, D144)

Run commands from `core/memory-engine/`. Keep the consumer, worker, journal exporter and drill runner in separate credential contexts. Never put DSNs, principals, prompts, tokens or memory content in metrics or alert labels.

## Audit the HTTP boundary

On PostgreSQL 16+, run this after migrations and changes to grants or role memberships. Point libpq at the **engine database** using the actual `apps/api` `POSTGRES_USER` login and its protected passfile, not the engine owner or runtime role. Repeat for every consumer login on that cluster.

```sh
PGUSER="$POSTGRES_USER" psql -X -v ON_ERROR_STOP=1 -f deploy/audit_consumer.sql
```

Require exit 0. A failed connection is not a passing audit. If the consumer is isolated on a different cluster or denied `CONNECT`, verify that isolation separately; don't grant access to run this check. The audit targets the default `cme_engine` schema. It checks effective privileges on tables, views and materialized views, including PUBLIC, columns and roles reachable via `SET ROLE`, even when schema access or RLS would hide rows. On failure block rollout, remove the offending grant or membership at its source (including default privileges), then rerun. Never share an owner login. CI exercises the same file against a migrated clone in `tests/integration/test_consumer_permissions_db.py`.

## Install monitoring

For one deployment, merge these jobs and rule file into Prometheus. Replace loopback addresses if necessary; keep unauthenticated endpoints on a private network. Use one `cme-ops` node_exporter with `--collector.textfile.directory=/var/lib/node_exporter/textfile_collector`. Restrict writes to trusted publishers and allow node_exporter to read the files.

```yaml
rule_files:
  - /etc/prometheus/operations.rules.yml
scrape_configs:
  - job_name: cme-host
    static_configs:
      - targets: ['127.0.0.1:8100']
  - job_name: cme-ops
    static_configs:
      - targets: ['127.0.0.1:9100']
```

Run `promtool check rules deploy/operations.rules.yml`, install that file, reload Prometheus, check both targets are up and route the alerts through Alertmanager. Import `deploy/operations.grafana.json` in Grafana and select that Prometheus data source. If `CMEHostTelemetryMissing` fires, check `/healthz`, `/metrics`, DB connectivity and runtime provisioning before interpreting missing series. Never grant consumer DB access to recover monitoring.

## Daily retention

Install the [maintenance units](README.md#running-the-worker-and-maintenance-scheduler). In `/etc/chronamind/worker.env` set `CME_DATABASE_URL`, `CME_RUNTIME_ROLE`, `CME_SCHEMA` and the complete comma-separated `CME_WORKER_USERS` list. Check `CME_MAINTENANCE_PROFILE` (falls back to `CME_PROFILE`) before changing expiry windows. With that environment, preview using `.venv/bin/python scripts/run_maintenance.py --once --dry-run`.

```sh
systemctl enable --now cme-maintenance.timer
systemctl list-timers cme-maintenance.timer
journalctl -u cme-maintenance.service --since yesterday
```

The timer runs daily with up to 15 minutes of jitter. Do not also schedule the continuous loop. On a failed cycle or no success in 26 hours, check tenant coverage, profile, DB and worker queue. After correcting the cause, `systemctl start cme-maintenance.service` runs `--once` (expiry, working purge and configured index jobs). Verify a fresh success, zero failed tenants and worker progress. A successful run cannot detect an omitted tenant.

## Erasure journal (T-48)

Follow [backup and restore policy](README.md#backup-and-restore-policy-a-014-v2-d119-v2-d122) for exporter grants, off-host shipping and replay. Install both `deploy/cme-erasure-journal.{service,timer}` units, reload systemd and enable `cme-erasure-journal.timer`. Use root-only `/etc/chronamind/journal.env` with `CME_JOURNAL_DATABASE_URL`, `CME_SCHEMA` and the matching `CME_DELETION_RECEIPT_KEY`.

The timer exports every five minutes. Investigate oldest pending deletion >300s or last export >600s ago, even if the pending count is zero. Check `journalctl -u cme-erasure-journal.service`, grants, disk space and state directory permissions. On the **live reconciled database only**, retry with `systemctl start cme-erasure-journal.service`. Verify the timestamp advances and pending deletions drain. Inspect off-host delivery separately: host gauges do not measure shipping. Ship within five minutes (ten-minute total exposure target).

During restore keep clients, timers and workers stopped. Require the newest off-host journal with `exported_at` at least the backup start; follow the linked replay procedure before resuming. Never export from the restored copy to manufacture freshness or use `--mark-reconciled` to bypass a failed replay.

## Publish drill and billing gauges

These are **not** host metrics. Use Bash and jq on the operations runner. Include this helper in each scheduled job. Publish atomically so a failed job leaves the previous timestamp visible, and alert on nonzero job exit immediately.

```bash
set -euo pipefail
publish() (
  dir=/var/lib/node_exporter/textfile_collector
  tmp=$(mktemp "$dir/.metrics.XXXXXXXX")
  trap 'rm -f "$tmp"' EXIT
  "$@" >"$tmp"
  chmod 0644 "$tmp"
  mv "$tmp" "$dir/$1.prom"
)
```

### Weekly restore rehearsal and after upgrades

Use an isolated test cluster with pgvector, `CME_TEST_DATABASE_URL` for a test administrator able to create databases and roles and bypass RLS, and compatible `pg_dump`/`pg_restore` or Docker. **Never use production credentials.**

```bash
restore() {
  uv run --no-sync python scripts/rehearse_restore.py --schema cme_engine --json |
    tail -n 1 | jq -erf deploy/restore-metrics.jq
}
publish restore
```

The final line is the JSON report. Require a seeded leak before replay, measured channels with zero leaks afterwards and blocked re-extraction. On failure or no success in eight days, retain the restricted report, check tool versions, grants and replay outcomes, and block restore sign-off until a clean rerun. This synthetic drill does not validate the actual off-host backup pair.

### Hourly LLM spend and budget

Scope a provider billing export to this deployment. Normalize **one** JSON snapshot for the current UTC month, e.g. `{"period":"2025-01","spend_usd":80,"budget_usd":100,"as_of":1735689600}` for January 2025. Both `period` (YYYY-MM) and `as_of` must match the current UTC month. Use actual month-to-date charges including retries, an approved positive monthly limit and the provider's observation time in Unix seconds, not the job start. Sum across providers before publication and use the oldest observation time. Do not substitute zero for missing charges. The engine's RLS-scoped `cost_event` ledger may contain unpriced attempts and does not establish complete provider billing.

```bash
billing() { jq -erf deploy/spend-metrics.jq /run/chronamind/billing.json; }
publish billing
```

At 80% reconcile usage with invoices, investigate retries and reduce nonessential work. At 100% enforce the provider cap or suspend paid jobs pending approval. Alerts do not enforce a hard ceiling. If samples disappear or age past two hours, check the billing feed, publisher and node_exporter; confirm the month reset and latest snapshot before clearing the incident.

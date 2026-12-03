# W5 research evidence

The [research specialist](../../../../.claude/agents/chronamind-research.md) maintains the AI-led studies. Its first investigations measured [G5 sample-size sensitivity and PostgreSQL controls](ai_g5_study.md) and [G5b stale form choices across synthetic schedules](ai_decision_clock.md). The [PostgreSQL follow-up](ai_pg_stale_v1.md) compares both policies on all three noise regimes for two prespecified users and records the accuracy loss under violation noise. Each record identifies the population, measurements, limitations and reproduction command.

## Development metering provenance

`dev_feasibility_live_llm.json` summarizes the historical development run. The `.example` endpoint and the provider and tariff labels in the three `dev_*.json` files are publication aliases. The export records token usage and the numeric reference rates used to price it. The statement reconciles 102 unique request receipts with the export for a total of $1.4469400 at those rates. An externally issued invoice would be needed to verify an actual charge.

Commit `788af852ad21f7aee4ad9e084525735609304ca0` updated the SHA-256 references for the redacted export and statement. The summary's `export_sha256` and `feasibility.export_sha256` identify the export bytes. Its `provider_statement_sha256`, the export's field of the same name, and `feasibility.budget.reconciliation.statement_sha256` identify the statement bytes. Each set of digests verifies against the files in its own revision.

For the pre-redaction source, use `e2fb17221108117e18714dcb9221270f21671cda`. The following command verifies either source file locally without printing its contents. Run it from the repository root and substitute `dev_provider_statement.json` to check the statement.

```bash
git show e2fb17221108117e18714dcb9221270f21671cda:core/memory-engine/reports/w5/dev_metering_export.json | sha256sum
```

# ChronaMind Memory Engine — Implementation Roadmap

> **Open Contribution Model (`V2-D139`):** Every unblocked task below is open to **any qualified developer or AI agent**. Tasks are governed strictly by technical prerequisites, contracts, and verifiable acceptance criteria — never personal ownership or artificial approval gates. New `V2-D##` decisions are proposed via PR and become binding when required CI checks pass, review under `REVIEW.md` resolves all threads, and the PR merges to `main`.

## 1. Current Baseline (Auto-Derived)

The bi-temporal substrate (`001`–`038`), scope-based RLS isolation, 33/33 wired public API operations, four-channel staged retrieval, two-phase deletion closure with erasure-journal restore reconciliation, two-lane semantic engine, evolving user model, HTTP host, and deployment smoke checks are implemented and enforced in CI.

Derive live counts directly from executable contracts and code:

```bash
cd core/memory-engine
uv run --no-sync python scripts/plan_status.py
uv run --no-sync python scripts/plan_status.py --check
```

---

## 2. Open Technical Workstreams

### Workstream A — Production Readiness & App-to-Engine Convergence (Issue `#79` / `V2-D140`–`V2-D144`)

Close the verified runtime gaps between the engine substrate, HTTP host, background workers, and consumer apps (`apps/api/`, `apps/studio/`).

| Task | Concrete Requirements & Scope | Verification Criteria | Dependencies |
|---|---|---|---|
| **A1. Public Turn Ingestion & Semantic Convergence (`V2-D140`)** | 1. Preserve authenticated `source.role` into `authority_rank` on API writes (`api/ingest_handlers.py`, `024_semantic_slot.sql` / new migration) instead of demoting non-turn writes to `THIRD_PARTY`.<br>2. Expose a governed turn/episode ingestion path over `/v1/call` that safely enqueues `semantic_extraction` under RLS (enabling `worker/loop.py` and held-out verification for HTTP clients).<br>3. Retire the hardcoded 3-slot classifier in `apps/api/app/services/memory_slots.py` once the engine slow lane handles open-slot extraction, entity resolution, and conflict adjudication end-to-end. | `app-engine-boundary` live tests verify a chat turn written over `/v1/call` is extracted, entity-resolved, conflict-adjudicated, and stored with `USER` authority rank; `apps/api/` tests and engine `verify` pass with zero cross-imports (`V2-D93`). | None |
| **A2. Host Config Hardening & Selector Parity (`V2-D141`, `V2-D14`)** | 1. Load an explicit `Profile` via `CME_PROFILE` in `host/service.py` and `scripts/run_host.py` so profile source filtering, retention defaults, durable promotion (`V2-D70`), and `expire` policy (`V2-D14`, unified via `profile.facet_expiry_days()`) are active over HTTP.<br>2. Require persistent `CME_PROVENANCE_KEY` in non-dev host mode (`T-10`).<br>3. Reconcile selector limits across `host/service.py`, `engine/export.py`, and `API_V2.md` to `MAX_SELECTORS = 16` returning `resource_limit` (HTTP 429) and accept structured `exact` / `with_visibility` selectors.<br>4. Document/enforce production rate limits (`CME_HOST_RATE_LIMIT_RPS`). | `tests/integration/test_host_e2e_db.py` verifies profile enforcement, cross-restart opaque handle stability, 16-selector cap with `resource_limit`, structured selectors, and `expire` applying `DEFAULT_FACET_EXPIRY_DAYS`. | None |
| **A3. Embedding Migration & Fuzzy Retrieval (`V2-D142`, `V2-D86`)** | 1. Add an async re-embedding backfill job and dual-model read cutover so switching `embedding_model` never blinds dense recall.<br>2. Support multi-dimension entity embeddings (or startup dimension check) beyond hardcoded `1024` in `semantic/entities.py`.<br>3. Upgrade the third hybrid arm in `engine/hybrid.py` from exact substring `ILIKE` to `pg_trgm` `similarity()` typo-tolerant ranking (using existing `trgm_schema()` / `trigram_token()` helpers). | Postgres integration tests verify recall stays non-empty during an `embedding_model` cutover, entity resolution works across configured dimensions, and misspellings match in the trigram arm without violating temporal filters. | None |
| **A4. LLM Resilience & Unified Cost Ledger (`V2-D143`)** | 1. Record slow-lane extraction and adjudication spend in `cost_event` (`036_cost_accounting.sql`, `worker/loop.py`).<br>2. Add per-tenant token/USD budget ceilings and provider circuit-breaking/backoff for sustained 429/5xx outages.<br>3. Preserve `T-40` (zero LLM calls inside open DB transactions). | Unit and worker integration tests verify `cost_event` captures slow-lane calls, budget caps fail closed with `resource_limit`, and sustained provider outages open the circuit without blocking the fast lane. | A1 |
| **A5. Pooled Worker, Postgres Reflection Queue & Telemetry (`V2-D144`)** | 1. Upgrade `scripts/run_worker.py` from a single connection to a pooled, auto-reconnecting concurrent worker with `/healthz` and `/metrics`.<br>2. Migrate `chronamind_cognition/scheduler.py::ReflectionQueue` off local single-host SQLite to a multi-replica-safe PostgreSQL queue.<br>3. Add a least-privilege aggregate metrics path (without granting `BYPASSRLS` to the HTTP host) covering queue depth, dead-letter rate, erasure-journal lag (`T-48`), and maintenance status. | Worker restart/disconnect tests pass; `deploy/ci_smoke.sh` verifies worker health/metrics; `tests/integration/test_host_e2e_db.py` confirms queue/journal metrics report under non-`BYPASSRLS` credentials. | None |

---

### Workstream B — Profiles, API Evolution & Consumer Applications (Issue `#79`)

Extend domain profiles and consumer-facing surfaces strictly over the public API (`V2-D07`, `V2-D08`, `V2-D17`).

| Task | Concrete Requirements & Scope | Verification Criteria | Dependencies |
|---|---|---|---|
| **B1. Declarative Profile Registry (`V2-D08`, `V2-D41`)** | 1. Add `profiles/research.json` and `profiles/enterprise.json` alongside `conversational.json` and `coding.json`, plus clean registry lookup (`list_profiles()`, `get_profile(name)` in `profile.py`).<br>2. Ship an append-only migration (`039_paper_source_type.sql` + paired rollback) admitting `paper` in `memory_evidence_source_type_check` and `grounding/sources.py` so `research.json` matches PostgreSQL.<br>3. Remove lingering `placeholder:V2-D14` markers in `profiles/coding.json`. | Profile conformance tests run all 4 profiles against one migrated schema with zero code branches in `src/custom_memory_engine/`; `tests/engine_source_identity.py` passes; migration 039 round-trips cleanly. | A2 |
| **B2. API Versioning & Export Download Contract (`V2-D17`, `V2-D99`)** | 1. Implement `V2-D17` wire-protocol version headers (`X-CME-API-Version`, `Deprecation`, `Sunset`) on `host/service.py` (`/v1/call`) and fail-closed rejection of unsupported versions.<br>2. Expose a public Tier C `serve_export` operation (wiring existing `engine/export.py::serve_snapshot`) in `api/contract.py` and `API_V2.md` so users can retrieve an active export manifest's payload subject to Channel 11 epoch invalidation. | `tests/test_api_contract.py`, `tests/integration/test_host_e2e_db.py`, and Channel 11 invalidation tests pass (`serve_export` refuses stale-epoch manifests after deletion). | None |
| **B3. Personal Digital Twin & Ethics Surface (`USER_MODEL.md`, `V2-D32`)** | Cross-workspace (`apps/api/app/api/v1/memory.py` + `apps/studio/`):<br>1. Expose `dissent`, `lift`, `constraints`, `move`, `export`/`serve_export`, and targeted `delete(scope="memory"\|"topic")` over `/api/v1/memory/*` (Tier C token only).<br>2. Render hypotheses visibly separate from facts with bounds and staleness labels; enforce `V2-D32` (expired personal abstractions require new evidence or user confirmation, never silent re-inference). | `apps/api/` tests, `app-engine-boundary`, and `apps/studio/` Playwright E2E (`npm run e2e:mock`) prove inferred artifacts never render as facts, dissent/lift flows work, and OpenAPI types (`src/api/schema.d.ts`) stay in sync. | B2 |
| **B4. Consumer Permission Audit & Operations Runbooks** | 1. Add an automated integration test proving the `apps/api/` runtime DB role has zero `SELECT`/`INSERT`/`UPDATE`/`DELETE` privileges on `cme_engine.*` tables (strictly HTTP-only via `host/`).<br>2. Add `deploy/` runbooks and Prometheus/Grafana dashboard definitions for retention jobs, `scripts/rehearse_restore.py`, and cost budgets. | Automated permission-audit test fails if consumer DB credentials can access engine tables; `deploy/ci_smoke.sh` and `scripts/verify_deploy_artifacts.py` remain green. | A5 |
| **B5. Coding-Agent MCP Adapter** | Deliver an MCP server adapter (`stdio` / `streamable-http`, outside `src/custom_memory_engine/`) exposing memory read/write/refute/delete tools over `POST /v1/call` using separate Tier B / Tier C credentials. | Integration tests exercise full coding-workflow read/write/refute flows over `/v1/call` with zero direct DB or engine imports. | B1 |
| **B6. Generated Reference Docs** | Generate API and profile reference markdown/HTML directly from `PLAN/V2/`, `api/contract.py`, and `profiles/*.json` via a single reproducible script (zero manually duplicated signatures). | One-command generation succeeds with zero broken links or signature drift (`scripts/plan_status.py --check`). | B2 |

---

### Workstream C — Confirmatory Evaluation, Ablations & Suite Release (Issues `#76`, `#80`)

Complete scientific evaluation and reproducible public release on top of the frozen statistical framework (`STATISTICS.md`, `USER_MODEL.md`, `G-TS`).

**Substrate Hypotheses Reference (`H1`–`H4`, from frozen `Graduation_Project_Proposal.md` §4):**
- **H1 (Bi-temporal history):** Proposed system (`P`) vs valid-time-only (`A2`) on `own_T`, framed as a cost/benefit frontier (`history-dependent` vs `present-state` strata).
- **H2 (Hybrid recall):** Hybrid dense + lexical + trigram (`P`) beats dense-only and lexical-only (intersection-union test) on `LongMemEval_S`.
- **H3 (Write-time grounding gate):** Gate reduces poisoning attack success rate vs `P-nogate` on `own_G` while keeping legitimate-update acceptance non-inferior.
- **H4 (Lineage deletion):** Zero leaks across all 12 in-boundary channels on `own_D` with exact one-sided 97.5% Clopper–Pearson upper bound.

| Task | Concrete Requirements & Scope | Verification Criteria | Dependencies |
|---|---|---|---|
| **C1. Confirmatory `own_P` & `own_U` Runs (`G5`, `G5b`)** | Execute prospective, randomly placed change-point runs on `research/benchmarks/own_P` and `research/benchmarks/own_U` (all three noise levels `(a)`, `(b)`, `(c)` in `USER_MODEL.md` §5.1, plus `X-nosticky` control for `UM8 = 0` over `K = 7` cycles) under `G-TS` (`scripts/check_test_split_gate.py`, signed `PilotFreeze`, sealed scoring, output to `reports/confirmatory/`). | Confirmatory report with Holm-adjusted CIs (`UM5` > `X-nomodel`, `UM8 = 0`, `UM4` within declared margin), `scripts/check_test_split_gate.py` green, and all negative/borderline outcomes reported verbatim. | A1 (if evaluating live LLM extraction) |
| **C2. Meta-Memory Coverage Gaps** | Define and implement per-entity/per-scope evidence coverage scoring in `engine/` (exposed additively on `QueryResult.coverage` / `Stats`) feeding conservative abstention when evidence coverage is below floor. | Unit + Postgres tests show abstention widens on low-coverage entities and narrows as grounded evidence accumulates; channel-integrity fuzz gates remain green. | None |
| **C3. Substrate (`H1`–`H4`), Transfer & Ablation Matrix** | 1. Run `H1`–`H4` under frozen `evaluation/stats/` rules.<br>2. Evaluate cross-profile transfer between `conversational.json` and `coding.json`.<br>3. Run cognition & personalization ablations (`X-static`, `X-nomodel`, `X-asserted-only`, `X-frozen`, `X-nosticky`, `X-noladder`, `X-nodecay`, `X-nohierarchy`) across a cost/latency/quality frontier (`reports/ablations/`). | Frontier and ablation tables with cluster-bootstrap / CP CIs for every configuration; zero unverified claims. | C1 |
| **C4. One-Command Reproduction & Suite Release (`#80`)** | 1. Add a single reproduction entry point (`scripts/reproduce_all.py`) regenerating published tables from logged artifacts with numeric ledger verification.<br>2. Package synthetic suites (`own_T`, `own_G`, `own_D`, `own_I`, `own_P`, `own_U`, `own_C`) under MIT with automated contamination/license checks.<br>3. Publish a data and privacy statement (`core/memory-engine/PRIVACY.md`) summarizing stored data, retention floors, 12-channel deletion, restore reconciliation, and explicit exclusions (`D-ENG-04`, `T-48`). | Clean-checkout reproduction passes; contamination scan passes with 0 hits; the privacy statement matches `DELETION_ORDER.md`, `USER_MODEL.md`, and `THREAT_MODEL.md`. | C3, B4 |

---

## 3. Scope Reduction Policy (If Time-Constrained)

**Core Rule:** Scope cuts may only defer **optional surfaces or secondary studies** — never epistemic separation (`I1′`/`I14`), deletion closure (`I8`/`I13`), scope isolation (`I7`), finite-sample verification (`STATISTICS.md`), or user-model honesty controls (`USER_MODEL.md` §8, including `X-nosticky`).

If prioritization is required, defer in this order:
1. Coding-agent MCP adapter (B5) & generated documentation site (B6).
2. Cross-profile transfer study (part of C3).
3. Meta-memory coverage gaps (C2 — retain conservative default abstention).
4. Rich PDT web UI in favor of API + CLI inspection (preserving fact/hypothesis separation and trust ladder).
5. Recommendation surface narrowed to decision support only (`USER_MODEL.md` §8).
6. `X-nohierarchy` ablation (never cut `X-nosticky`).

---

## 4. Dependency Overview

```mermaid
flowchart LR
    Base["Shipped Substrate & Runtime<br/>(Verified via scripts/plan_status.py)"] --> WA["Workstream A<br/>Production Convergence & Hardening<br/>(V2-D140..V2-D144)"]
    Base --> WB["Workstream B<br/>Profiles, API & Consumer Apps (#79)"]
    WA --> WB
    WA --> WC["Workstream C<br/>Confirmatory Eval, Ablations & Release<br/>(#76, #80)"]
    WB --> WC
```

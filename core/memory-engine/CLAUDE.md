# ChronaMind Memory Engine — Developer & AI Agent Guide

This guide governs `core/memory-engine/` (CPython **3.12**, independent Ruff/Pyright/lockfile) and supplements the root [`CLAUDE.md`](../../CLAUDE.md) and [`REVIEW.md`](../../REVIEW.md). The engine is a PostgreSQL-backed bi-temporal cognitive memory substrate supporting episodes, claims, procedures, and abstractions with scope-based RLS isolation, staged four-channel retrieval, transitive deletion closure, and an unprivileged cognition/user-model layer.

---

## Authority Order

When code and specifications are read together, precedence is:

1. **Executable contracts & tests** (`src/custom_memory_engine/api/contract.py`, `src/custom_memory_engine/schema/migrate.py`, `tests/`).
2. **[`PLAN/V2/ARCHITECTURE_V2.md`](PLAN/V2/ARCHITECTURE_V2.md)** — core model: orthogonal axes (`kind × retention × lifecycle`), closed transition table, scope hierarchy, five-stage retrieval, deletion ordering, and invariants (`I1′`–`I17`).
3. **[`PLAN/V2/DECISIONS_V2.md`](PLAN/V2/DECISIONS_V2.md)** — binding architectural decisions (`V2-D01`–`V2-D144`).
4. **[`PLAN/V2/INVARIANT_LEDGER.md`](PLAN/V2/INVARIANT_LEDGER.md)** — enforcement status (`ENFORCED` / `PARTIAL` / `UNENFORCED` / `PLANNED`), `path::symbol` sites, and regression tests for every declared invariant.
5. **[`PLAN/V2/THREAT_MODEL.md`](PLAN/V2/THREAT_MODEL.md)** — tracked security and isolation threats, mitigations, and tests.
6. **[`PLAN/V2/CHANNELS.md`](PLAN/V2/CHANNELS.md)**, **[`PLAN/V2/DELETION_ORDER.md`](PLAN/V2/DELETION_ORDER.md)**, **[`PLAN/V2/STATISTICS.md`](PLAN/V2/STATISTICS.md)**, **[`PLAN/V2/USER_MODEL.md`](PLAN/V2/USER_MODEL.md)** — domain contracts for channels, two-phase deletion, finite-sample verification, and the evolving user model.
7. **[`PLAN/V2/ROADMAP_V2.md`](PLAN/V2/ROADMAP_V2.md)** — open technical workstreams and dependencies (any contributor or AI agent may pick up any unblocked task, `V2-D139`).
8. **[`PLAN/CONTRIBUTING.md`](PLAN/CONTRIBUTING.md)** — contributor workflow, review policy (§1.1), branch protection (§1.2), and repository security settings (§1.3).

Frozen research records (`Graduation_Project_Proposal.md`, `Methodology_and_Consistency_Checklist.md`, `CHANGELOG.md`) are checksum-bound (`validation/document_hashes.txt`); never modify them to satisfy a test.

---

## Architecture & Runtime Boundaries

- **Single API entry point.** `api/entry.py::Engine.call` authorizes tier/role, validates arguments against `api/contract.py`, enforces declared preconditions (`CONDITION_CHECKS`, `CONDITION_ORDER`), dispatches handlers wired by `api/wiring.py::wire_engine`, and maps failures to the seven static codes of `PLAN/V2/API_V2.md` §1.1 (`internal_error` carries no detail and is emitted only by `Engine.call`).
- **Single tenant boundary.** Every database statement runs inside `api/runtime.py::Runtime.session` -> `security/scoping.py::tenant_scope`, setting `SET LOCAL ROLE` to the restricted `NOSUPERUSER NOBYPASSRLS` role and `set_config('app.user_id', …, true)` in one transaction. PostgreSQL Row-Level Security determines visibility, making absent and unreadable rows indistinguishable (`T-11`, `T-18`). Exact grants live in `security/provisioning.py::TABLE_GRANTS` and `security/rls.sql`.
- **Database-enforced invariants.** Lifecycle legality, provenance, belief-time watermarks, scope read policies, composite tenant foreign keys, association caps, procedure shape, and entry records are enforced by PostgreSQL `CHECK`/`EXCLUDE` constraints and deferred constraint triggers — never only in Python handlers.
- **Append-only migrations.** `MIGRATIONS` in `schema/migrate.py` is strictly append-only and checksum-verified. A new migration requires: SQL file under `schema/`, paired rollback under `schema/rollback/` restoring the exact prior catalog fingerprint, registration in `MIGRATIONS`, an integration test, and documentation in `schema/README.md`. Never edit shipped migrations.
- **Query embedding & read relevance.** `ReadHandlers` owns query embedding (same model as write-time document embedding, joining dense recall on `embedding_model`, gracefully degrading to lexical arms if unavailable). Optional ONNX reranking/relevance gating runs outside any open database transaction.
- **Two-lane ingestion & worker.** Fast lane commits raw evidence durably; asynchronous worker (`custom_memory_engine.worker`, started via `scripts/run_worker.py`) runs semantic extraction, embedding, and adjudication **outside open database transactions** (`semantic/judgements.py`), then writes under the tenant runtime role inside the deletion-epoch fence (`F5`).

### Semantic Layer (`src/custom_memory_engine/semantic/`)

Turns natural language into typed candidates committed through `api.ingest_handlers` / `engine.ingest.apply_candidate` without weakening any substrate invariant:

| Module | Responsibility | Key Invariant |
|---|---|---|
| `contracts.py` | Typed boundary & protocols (`StructuredExtractor`, `RelationAdjudicator`, `Embedder`) | Zero provider SDK imports; enums match canonical definitions (`tests/test_semantic_contracts.py`) |
| `grounding.py` | Quote & specifics verification | NFC + whitespace normalization only; rejects empty or 1-char quotes |
| `authority.py` | Source precedence (`USER > SYSTEM > ASSISTANT > THIRD_PARTY`) | Matches schema `authority_rank`; weaker source never supersedes stronger |
| `slots.py` | Open slot-key normalization | Matches schema `CHECK` (`memory_version_semantic_slot_check`) |
| `temporal.py` | Time-bound validation | Aware, ordered, anchored, non-empty; only `planned` may start after utterance |
| `entities.py` | Cascaded entity resolution | Vector proposals stay `unresolved` unless adjudicated; out-of-set IDs abstain |
| `conflict.py` | Recall -> adjudicate -> commit | GiST exclusion constraint holds final authority |
| `ingestor.py` | Two-lane orchestration | One clock tick per tx; refusals are typed outcomes, never silent drops |
| `slow_lane.py` | Claim -> model -> complete | Writes run under runtime role; stale deletion epoch terminates immediately |
| `judgements.py` | Pre-transaction model answers | Replay-only inside write transactions; abstains on unrecorded queries |

### Provider Integrations (`src/custom_memory_engine/integrations/`)

All provider SDKs, wire protocols (`openai_compatible.py`, `anthropic_messages.py`, `wire.py`), ONNX runtimes (`onnx_embedder.py`), and environment-driven model configuration (`CME_EXTRACTOR_MODEL`, `CME_ADJUDICATOR_MODEL`, `CME_ENTITY_ADJUDICATOR_MODEL`, `CME_LLM_PROTOCOL`) live exclusively here. Never hardcode model IDs in engine source (`tests/test_integrations.py`).

---

## Critical Pitfalls & Rules

1. **Every fix needs a control test.** A bug fix must include a regression test that fails against unmodified code; every security or integrity guard requires both a refusal case and a positive control.
2. **Keep SQL/Python twins synchronized.** `engine/procedure_shape.py` <-> migration 21, `scope/access.py::rls_read_using` <-> migration 11, `model/axes.py::LEGAL_LIFECYCLE` <-> migration 7. Never update one without the other.
3. **Deferred constraint triggers fire at `COMMIT`.** Register any new deferred archival/deletion trigger in `engine/deletion.py::ARCHIVAL_GUARD_TRIGGERS`.
4. **Never gate `SECURITY DEFINER` on session GUCs alone.** Any session can set `app.user_id` or `app.deletion_active`; privileged functions must require a durable in-transaction row, pin `search_path`, and revoke `EXECUTE` from `PUBLIC`.
5. **Literal prefix matching for scopes — never `LIKE`.** Scope paths end with `/` and match via `pg_catalog.starts_with` (`scope/paths.py`); malformed scopes raise grammar errors, not `forbidden`.
6. **Epistemic honesty.** Never use `archived` as a lifecycle value (`retired` is the lifecycle) and never persist `stale` (derived from provenance closure). Every read path (`query`, `get`, `change`, `refine`) must route through `engine/channels.py::assemble` so verified abstractions never render bare without bounds (`BoundedFact`).
7. **pgvector & pg_trgm SQL details.** Always format `halfvec` literals via `engine.hybrid.vector_literal` (`[...]`), and resolve `similarity()` through `engine.hybrid.trgm_schema` rather than `pg_catalog.similarity`.
8. **Keep contracts & ledger in sync.** Update `PLAN/V2/INVARIANT_LEDGER.md`, `PLAN/V2/API_V2.md`, `PLAN/V2/THREAT_MODEL.md`, or `PLAN/V2/DECISIONS_V2.md` in the same commit as behavioral changes, and validate with `scripts/plan_status.py --check` and `scripts/check_evidence.py`.
9. **Coding conventions.** Async everywhere below the API; parameterized SQL only; `Runtime.table()` for identifiers; static error codes with `raise … from None` (never leak IDs, paths, or content); `structlog` lowercase_underscore events with zero content keys (`security/audit_guard.py`); full type hints passing `pyright` standard mode; `ruff` line length 119.

---

## Verification Commands

Run inside `core/memory-engine/`:

```bash
# Fast iteration (unit tests, no database)
uv run --no-sync pytest -q -m 'not integration'

# Full static gates (CI `static`)
uv run --no-sync ruff check src tests research/benchmarks evaluation scripts
uv run --no-sync ruff format --check src tests research/benchmarks evaluation scripts
uv run --no-sync pyright
uv run --no-sync python -m tests.engine_source_identity
md5sum -c validation/document_hashes.txt
python3 validation/mechanical_checks.py Graduation_Project_Proposal.md Methodology_and_Consistency_Checklist.md CHANGELOG.md
diff <(python3 validation/cp_bounds.py) validation/cp_bounds.output.txt
uv run --no-sync python scripts/check_statistics.py
uv run --no-sync python scripts/plan_status.py --check
uv run --no-sync python scripts/check_test_split_gate.py
uv run --no-sync python scripts/verify_deploy_artifacts.py

# Full PostgreSQL integration suite (CI `verify`)
docker compose --env-file .env -p cme-verify up -d --wait
uv run --no-sync pytest -q -n auto
docker compose --env-file .env -p cme-verify exec -T db psql -U cme_test -d cme_compatibility -v ON_ERROR_STOP=1 < validation/bitemporal_checks.sql
docker compose --env-file .env -p cme-verify down -v
```

Database URLs (`CME_DATABASE_URL` for migrations, `CME_TEST_DATABASE_URL` for tests) must explicitly name host, user, and database; the migration runner never reads `.env` automatically:

```bash
uv run python -m custom_memory_engine.schema.migrate status --schema cme_engine
uv run python -m custom_memory_engine.schema.migrate apply  --schema cme_engine
```

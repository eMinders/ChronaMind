# ChronaMind Memory Engine — Architecture Decision Record

This document is the binding record of architectural decisions (`V2-D01`–`V2-D144`) governing the memory engine. Decisions are grouped by domain and reflect the verified state of the codebase and target architecture. For detailed schemas, API signatures, and enforcement sites, see [`ARCHITECTURE_V2.md`](ARCHITECTURE_V2.md), [`API_V2.md`](API_V2.md), and [`INVARIANT_LEDGER.md`](INVARIANT_LEDGER.md).

---

## 1. Data Model, Axes & Epistemic Lifecycle

- **V2-D01 — Orthogonal memory axes (`kind × retention × lifecycle`):** Decompose memory types into three independent axes (`kind`: `episode | claim | procedure | abstraction`; `retention`: `working | session | durable`; `lifecycle`: `observed | asserted | inferred | contested | retired`), replacing the legacy single `layer` enum (`model/axes.py`, `005_axes.sql`).
- **V2-D02 — Two admission policies (grounding & soundness):** Grounded writes (`observed` / `asserted`) require traceable evidence; inferred artifacts (`inferred`) enter under soundness rules and can never silently factify.
- **V2-D03 — Abstractions as first-class artifacts with counter-support *(amended by `V2-D18`)*:** Abstractions are first-class artifacts carrying explicit support/contradiction ledgers. The original requirement for a non-empty counter-evidence set is superseded by `V2-D18` (a counter-set may be empty if refutation attempts were genuinely executed and recorded).
- **V2-D04 — Association graph separated from provenance:** Navigational/semantic associations (`association`) are strictly separate from epistemic derivation (`memory_derivation` / `memory_evidence`); associations never confer grounding or truth.
- **V2-D10 — Retention orthogonal to answerability:** Retention governs storage lifetime, not epistemic belief status (`I6`).
- **V2-D13 — Association degree cap:** Cap per-artifact association degree (`default = 32`, configurable range `1..1024`), reject self-loops, serialize endpoint checks with sorted-endpoint advisory locks, and map overflow to `ERRCODE 54000` / `resource_limit` (`003_association_cap.sql`, `010_structural_tables.sql`). Currently enforced statically at `32` with 10 built-in association types in SQL; per-profile `degree_cap`/`extensions` wiring remains future work.
- **V2-D14 — Per-facet abstraction expiry defaults:** Default expiry windows by user-model facet: `preference = 180d`, `goal = 90d`, `constraint = 365d`, `context = 14d`, `decision_pattern = 365d`, `meta_preference = 180d` (`profile.py::DEFAULT_FACET_EXPIRY_DAYS`). Verification and `expire` must share the same merged policy (`facet_expiry_days()`).
- **V2-D24 — `stale` derived from provenance closure:** Staleness is computed from the transitive provenance closure (five causes: retired/deleted source, newer method version, failed support clause, source-set hash mismatch, or `now > expires_at`) and is never persisted as a mutable column (`engine/staleness.py`).
- **V2-D25 — Principal-scoped opaque entities:** Entities are scoped per principal with opaque IDs (`entity`), preventing cross-tenant identity leaks (`T-09`).
- **V2-D29 — Retention floors by kind:** Minimum retention policies apply per artifact kind (`claim` and `abstraction` must be `durable`; `episode` and `procedure` may be `working`, `session`, or `durable`), enforced in both `model/axes.py` and PostgreSQL (`006_facet_floors.sql`).
- **V2-D38 — `archived` maps to `retired`:** Historical archival maps strictly to `lifecycle = 'retired'`; retention never encodes belief status.
- **V2-D41 — Grounding per declared source type:** Grounding validates each evidence row against its declared source type (`008_source.sql`, `016_source_types.sql`, `017_declared_source_types.sql`). PostgreSQL currently admits five source types: `turn | external | tool | file | event` (`paper` is reserved for a future research-profile migration).
- **V2-D59 — `I10` applies to explicit withdrawal:** Explicit user withdrawal retires a belief without requiring counter-evidence cost.
- **V2-D61 — Lifecycle entry records bind the application role:** Lifecycle transitions require their accompanying audit/adjudication/verification records (`007_lifecycle_guard.sql`, `014_entry_records.sql`) enforced under the non-superuser runtime role.
- **V2-D70 — Durable promotion event:** Deriving a durable artifact from a session source promotes that source to `durable` so provenance cannot dangle (requires active profile retention policy; see `V2-D141`).
- **V2-D71 / V2-D74 — Explicit cross-scope entity links & foreign-key subjects:** Cross-scope entity equivalence is stored explicitly in `entity_link` (`018_scope_entity_links.sql`); claim `subject_entity` is a real foreign key (`019_subject_entity.sql`).
- **V2-D77 — Separate `procedure_shape` table:** Procedure `preconditions` and `steps` live in `procedure_shape` (`021_procedure_shape.sql`), separate from `outcome_stats` (`020_outcome_stats.sql`).
- **V2-D82 — Close-then-insert belief re-issuance:** Updating a belief closes the prior version's temporal range and inserts a new version preserving lineage (`engine/transactions.py`).
- **V2-D87 — Closed structure, open domain vocabulary, quarantined third-party evidence:** Structural axes and contracts stay closed while domain predicates/slots remain open (`013_generic_predicates.sql`); third-party/unverified sources cannot bypass grounding quarantine.
- **V2-D110 — Commit-time structural provenance:** Structural artifacts (`entity`, `entity_link`, `association`, `procedure_shape`, etc.) record commit-time provenance in `artifact_provenance` (`029_artifact_provenance.sql`; separately, `035_fail_closed_provenance.sql` hardens `enforce_provenance()` on `memory_version` against archived tombstones).
- **V2-D132 — Versioned preference adaptation:** Distinguish temporary contextual exceptions from standing default preferences when updating versioned user preferences (`semantic/contextual.py`; currently opt-in via environment flags while convergence under `V2-D140` completes).

---

## 2. Temporal Semantics & Clocks

- **V2-D06 — Three clocks (event / observation / belief):** Distinguish event time (when something occurred), observation time (when evidence arrived), and belief/recorded time (engine clock watermark, `009_clocks.sql`).
- **V2-D73 — Engine-owned reference clock (`ρ`):** `query` reads time through the engine clock; callers never supply a reference instant to forge belief time. Only `audit_as_of` routes to `audit`.
- **V2-D81 — `change` diffs two `historical_as_of` views under `ρ`:** Change queries compare belief states across two instants without association expansion.

---

## 3. Scope Isolation, Security & Tenancy

- **V2-D05 — Scope hierarchy replaces bare `user_id`:** Hierarchical scope paths (`011_scope.sql`) support personal, project, shared, and enterprise namespaces.
- **V2-D27 / V2-D35 — Mandatory trailing separator & literal prefix matching:** Scope paths always end with `/`. Matching uses literal prefix comparison (`pg_catalog.starts_with`); SQL `LIKE` is forbidden to prevent wildcard injection (`T-01`, `T-02`).
- **V2-D36 / V2-D45 — Minimal scope-membership ACL enforced by RLS:** `scope_grant` (`002_scope_grants.sql`) defines read access; PostgreSQL Row-Level Security enforces the ACL directly from `app.user_id` rather than evaluating query selectors or a session prefix GUC.
- **V2-D37 — Unreadable provenance renders as an opaque handle:** When a caller can read a derived artifact but lacks read access to an upstream source, provenance exposes a keyed opaque handle instead of leaking source content or foreign paths (`T-10`; see `V2-D141` for host key persistence).
- **V2-D53 — Read-only grants:** Cross-user grants are read-only; writes and deletions land exclusively in the caller's own namespace.
- **V2-D54 — Database-enforced tenant integrity:** Composite tenant keys (`004_tenant_integrity.sql`), pinned `search_path` on `SECURITY DEFINER` functions, and least-privilege runtime roles (`NOSUPERUSER NOBYPASSRLS`) enforce isolation inside PostgreSQL.
- **V2-D60 — Migration runner lifts `FORCE ROW LEVEL SECURITY` atomically:** Schema migrations run in atomic transactions that temporarily lift `FORCE RLS` only inside the migration body and restore it before commit.
- **V2-D64 / V2-D65 — Sub-scopes & grammar errors:** Sub-scopes (including enterprise roots) are admissible (`015_subscopes.sql`); malformed scope paths fail with `validation_error`, not `forbidden`.
- **V2-D113 — Visibility writing & cross-user grant reads *(amended by `V2-D129`)*:** Cross-user visibility sync (`032_visibility_sync.sql`) governs shared reads; cross-namespace moves remain forbidden. The original deferral of same-namespace `move` is superseded by `V2-D129`.
- **V2-D116 — No plaintext memory content cache in API clients:** Consumer HTTP clients must not cache plaintext memory content locally (`apps/api/app/services/memory_engine.py`).
- **V2-D117 — Transport-layer rate limits and concurrency bounds on `host/`:** The HTTP host enforces request body caps (`1 MiB`), in-flight concurrency caps (`max_inflight`, `per_principal_max_inflight`), and configurable per-principal rate limits (`CME_HOST_RATE_LIMIT_RPS`; see `V2-D141`).
- **V2-D120 — Delegating service tokens:** Host service tokens carry a fixed tier (`B` for agent read/write, `C` for user inspector/admin) and act only for the authenticated `principal` passed per call (`T-42`).
- **V2-D123 / V2-D124 / V2-D127 — Hardening & per-principal read-store bounds:** Process-local read/cost stores (`ResultStore`, `CostStore`) enforce per-principal fair-eviction capacity bounds (`T-47`; `ClosureCache` remains a shared non-functional 4096-entry recomputation cache).
- **V2-D129 — Same-namespace `move` *(amends `V2-D113`)*:** Tier C operation `move` (`api/contract.py`, `api/move.py`) re-files a memory version within its owner's own namespace by closing the old version and creating a successor in the target sub-scope, preserving cross-tenant isolation.

---

## 4. Public API, Profiles & Boundary

- **V2-D07 — Cognition is an unprivileged client *(operation list superseded by `V2-D39`)*:** Cognition and reflection run exclusively through the public API (`Engine.call`), holding no raw-table or internal write privileges.
- **V2-D08 — Profiles as data, never forks:** Conversational, coding, research, and enterprise domains share one codebase and schema (`tests/engine_source_identity.py`, `dual-profile` CI; `conversational` and `coding` profiles are shipped, `research` and `enterprise` profiles are tracked in `ROADMAP_V2.md`).
- **V2-D17 — Public API stability & versioning policy *(resolved)*:** Wire protocol uses explicit URL major versioning (`/v1/call`). Within a major version, changes must be strictly additive and backward-compatible (optional request fields, additive response fields, new operations). Breaking changes require a new major version prefix (`/v2/call`), explicit `Deprecation` / `Sunset` headers, and a minimum 90-day / one-minor-release deprecation window. Tier B uses the same versioned contract with no separate experimental fork.
- **V2-D39 / V2-D46 / V2-D47 — Public API contract & two-tier matrix *(supersedes `V2-D07`'s 5-call list)*:** The authoritative surface is `API_V2.md` / `custom_memory_engine.api.contract` (35 operations across Tier B and Tier C after `V2-D140` and `V2-D99`, with `admin` as a role within Tier C, explicit preconditions, and `retract` retired in favor of `retract_own`).
- **V2-D58 — Seven-code static error contract:** `internal_error` is the seventh error code in `API_V2.md` §1.1 (never declared per operation; signals an unexpected engine fault without leaking internal state).
- **V2-D63 / V2-D97 — Complete operation wiring:** All 35 public operations are wired through `api/entry.py` (`api/wiring.UNWIRED_OPERATIONS` is empty).
- **V2-D67 / V2-D68 / V2-D69 — Profile binding & explicit full scope paths:** Profiles bind at handler registration, never per call; writes must name explicit full scope paths; bound profiles admit only their declared source types (see `V2-D141` for HTTP host profile loading).
- **V2-D93 — Narrow HTTP boundary with FastAPI app:** `apps/api/` communicates with `core/memory-engine/` strictly over `POST {MEMORY_ENGINE_URL}/v1/call`; direct Python imports across the boundary are forbidden.
- **V2-D96 — HTTP host, refutation, and async worker lane:** `host/` serves `/v1/call`, supports `refute`, and coordinates with the asynchronous semantic worker lane.

---

## 5. Retrieval, Channels & Semantic Processing

- **V2-D11 / V2-D76 — Five-stage retrieval pipeline:** `plan -> candidate_generation -> expansion -> filter_rerank -> assemble`. Temporal predicates execute in `candidate_generation` before `LIMIT`; usage/outcome ordering executes inside `assemble` after channel routing.
- **V2-D28 / V2-D48 — Four derived retrieval channels:** Every response separates `facts`, `hypotheses`, `procedures`, and `conflicts` (`CHANNELS.md`, `C-P1`–`C-P6`, `R1`–`R5`). Channel membership is derived from axes and lifecycle, never manually overridden.
- **V2-D75 — Intra-channel procedure ranking:** Procedures rank by recorded outcome rate within the `procedures` channel only, never crossing channel boundaries.
- **V2-D78 / V2-D79 — Bounded association expansion:** `query` expands over associations within a recorded hop budget and page cap; candidate `limit` bounds seeds.
- **V2-D80 — Explicit conflict counterparts:** Conflicts load their counterparts from `memory_conflict` / `association` edges rather than inferring them from the candidate page.
- **V2-D83 — Scoped `refine` drill-down:** `refine` drills into a prior result handle under the recorded read set using a deterministic vocabulary.
- **V2-D86 — Text ranking with temporal filter intact:** `query` ranks caller text across dense vector (`halfvec`), full-text lexical (`tsvector`), and `pg_trgm`-indexed substring (`ILIKE`) arms (`023_multilingual_index.sql`, `engine/hybrid.py`) while keeping temporal predicates as strict filters. *(Note: the third arm currently performs exact substring `ILIKE` matching; true fuzzy typo-tolerant `similarity()` ranking is a planned retrieval improvement.)*
- **V2-D88 — LLM owns semantics; deterministic code owns invariants:** Language models handle extraction, intent, conflict semantics, and candidate proposals; deterministic Python and PostgreSQL triggers enforce grounding, tenancy, lifecycle transitions, budgets, and statistical admission.
- **V2-D89 — Conflict resolution (`recall -> adjudicate -> commit`):** Semantic adjudication proposes resolution; PostgreSQL exclusion/GiST constraints hold the final integrity guarantee.
- **V2-D90 / V2-D95 / V2-D101 — Cascaded entity resolution:** Entity resolution runs against the real `entity` table in a deterministic-to-semantic cascade; embeddings propose candidates and never auto-merge ambiguous identities without adjudication.
- **V2-D91 / V2-D106 / V2-D115 — Two-lane ingestion:** Fast lane commits durable raw evidence immediately; slow lane runs asynchronous semantic extraction/adjudication under the tenant's runtime role inside the deletion fence (`024_semantic_slot.sql`, `semantic/judgements.py`; see `V2-D140` for HTTP/app convergence).
- **V2-D94 / V2-D98 / V2-D100 / V2-D102 / V2-D104 / V2-D107 — Embedding, model selection & read relevance gate:** Query (`query=True`) and write (`query=False`) paths share consistent embeddings (`026_entity_embedding.sql`); models are selected empirically on labelled cases; read paths support optional ONNX relevance gating outside open transactions (`T-35`, `T-40`); entity adjudication optimizes write-outcome error profile.
- **V2-D121 — Semantic, language-independent slot classification *(retired in `apps/api/` by `V2-D140`)*:** Slot classification is semantic and language-agnostic rather than English keyword lists; open-slot extraction, entity resolution, and conflict adjudication now execute in the engine slow lane (`worker/loop.py`) fed by public `ingest_turn` (`V2-D140`).

---

## 6. Deletion, Export & Backup/Restore Recovery

- **V2-D09 — Correctness-unbounded deletion closure:** Deletion traverses the full transitive provenance closure (`DELETION_ORDER.md`, `022_deletion_through_cognition.sql`); depth caps may never leave surviving derived rows.
- **V2-D50 / V2-D51 — Two-phase deletion reconciliation & global lock ordering:** Deletion follows deterministic lock ordering across scopes (`I9`) and reconciles all 12 derived/index/cache/entity channels completely.
- **V2-D72 — Safe working-scope purge (`PW-1`):** `purge_working` deletes only working episodes not cited as evidence by any surviving row.
- **V2-D99 / V2-D109 — Durable export manifests:** `export` writes a durable manifest keyed by `(user, epoch, digest)` in `export_snapshot` (`025_export_snapshot.sql`, `028_export_snapshot_cascade.sql`), deleted with its user. The public Tier C `serve_export` operation serves a manifest's payload subject to channel 11 epoch invalidation under the deletion advisory lock and re-checks every frozen id against the caller's current read set (a snapshot captured before a later deletion, or whose ids are no longer readable, is refused).
- **V2-D108 / V2-D111 — Orphaned entity & per-memory entity erasure:** Deletion removes orphaned entities and per-memory entity mentions (`027_entity_erasure.sql`, `030_entity_mentions_and_erasure.sql`).
- **V2-D119 — Operational backup/restore, maintenance & metrics:** Scheduled maintenance, backup/restore rehearsal (`scripts/rehearse_restore.py`), and operational metrics (`036_cost_accounting.sql`) are first-class operational requirements (extended to slow-lane and worker telemetry by `V2-D143` and `V2-D144`).
- **V2-D122 / V2-D125 / V2-D126 / V2-D128 — Erasure journal & restore identity witness:** Deletions record tamper-evident erasure markers (`033_erasure_markers.sql`, `034_restore_identity_witness.sql`, `scripts/erasure_journal.py`) paired with backup recovery points so restoring an older backup automatically re-applies every subsequent deletion (`T-46`, `T-49`).

---

## 7. Statistical Soundness, Cognition & Evolving User Model

- **V2-D12 — Verification precedes feature:** Every statistical or safety mechanism ships with executable verification before feature expansion.
- **V2-D15 — Calibration & conformal separation *(resolved by `V2-D19` and `V2-D23`)*:** Admission uses exact finite-sample Clopper–Pearson bounds (`V2-D19`), never Platt/isotonic calibration or ECE gates; conformal prediction is restricted to blocked/adaptive monitoring intervals (`V2-D23`).
- **V2-D16 — Human fact/hypothesis detectability study (`S8`) *(resolved)*:** Human-participant evaluation (`S8`, alongside `H5`) is out of scope for the engineering/automated roadmap and may run only if an independent institutional ethics review and participant consent protocol are explicitly approved.
- **V2-D18 — Three-state evidence ledger *(amends `V2-D02`, `V2-D03`)*:** Evidence opportunities track `supporting`, `contradicting`, and `undetermined` states (`o = s + k + u`) with partial-identification bounds and `MIN_REFUTATION_ATTEMPTS = 3` (`STATISTICS.md`).
- **V2-D19 / V2-D30 / V2-D40 — Exact finite-sample admission bound:** Clopper–Pearson lower bounds (`tau_confidence = 0.90`, `tau_coverage = 0.60`, one-sided 97.5% tail) gate `verify` (not initial hypothesis creation), replacing ECE gates (`soundness/admission.py`, `031_verification_artifacts.sql`, `037_negative_control_pins.sql`).
- **V2-D20 — Always-valid repeated looks:** Sequential re-checking uses always-valid / Holm family-wise error control (`engine/heldout_admission.py`, `STATISTICS.md`).
- **V2-D21 — Disjoint verification with two baselines:** Held-out verification is temporally/contextually disjoint from training evidence (`V2-D112`) and compared against majority and permutation-null baselines.
- **V2-D22 / V2-D31 — Sparse users via hierarchical partial pooling:** Sparse-user estimates pool over a **90-day rolling window** requiring a **cohort minimum of `>= 10` users**, falling back conservatively to a uniform `Beta(1, 1)` prior when below floor. *(Currently implemented in `evaluation/stats/pooling.py` for evaluation; runtime integration is optional.)*
- **V2-D23 — Blocked/adaptive conformal monitoring only:** Conformal prediction is permitted only in blocked/adaptive monitoring form and never as an admission gate. *(Currently implemented in `evaluation/stats/temporal.py` for evaluation.)*
- **V2-D26 — Evolving user model is core and uncuttable:** The evidence-grounded user model (`USER_MODEL.md`) is a first-class view over Tier A artifacts, never a separate shadow store.
- **V2-D32 — Personal-profile abstraction expiry behavior *(resolved)*:** When a user-model abstraction expires (`now > expires_at`), derived staleness (`I13`/`V2-D24`) demotes it out of `facts` into `hypotheses` (marked `stale`). Personal profiles never silently re-derive an expired trait without new post-expiry grounded evidence or explicit user confirmation.
- **V2-D33 / V2-D34 / V2-D105 — Sticky dissent & explicit lifting:** Refuting a user-model element records a `negative_constraint` that persists **indefinitely** in runtime (`010_structural_tables.sql`) blocking silent re-inference until explicitly lifted via `lift` on new grounded evidence (`V2-D105`). `K = 7` reflection cycles (`V2-D34`) is the `UM8` evaluation measurement horizon, not a runtime expiry timer.
- **V2-D92 / V2-D114 — Model-proposed, statistically-admitted cognition:** LLMs propose candidate patterns/abstractions; deterministic statistics and held-out verification gate admission.
- **V2-D42 / V2-D84 / V2-D118 / V2-D133 / V2-D136 / V2-D137 — Evaluation & scientific integrity:** Confirmatory test splits are protected by `scripts/check_test_split_gate.py` (`G-TS`); Suite `D` preserves scenario-level sample sizes across all four channels; judge floors are verified from assets (`scripts/check_judge_floor.py`); preference studies separate language interpretation, write outcomes, and provider identity; provisional runs are reported honestly as provisional until independent prospective runs satisfy `G-TS`.

---

## 8. Engineering Governance & Open Contribution

- **V2-D43 / V2-D44 / V2-D49 / V2-D52 / V2-D55 / V2-D56 / V2-D62 / V2-D66 / V2-D103 — Baseline, migration, and CI discipline:** The frozen v1 substrate baseline (`cme-v1.0.0`), append-only checksum-verified migrations (`001`–`041`), executable invariant/contract tests, and live deployment smoke tests (`deploy/ci_smoke.sh`) remain mandatory CI gates.
- **V2-D57 / V2-D85 — Repository-owned automated PR review:** PR review follows the repository-owned procedure in `.claude/skills/review-pr/SKILL.md` and `REVIEW.md` (read from the trusted base branch); no GitHub approval is fabricated to satisfy branch protection.
- **V2-D139 — Open Contributor Model *(supersedes `V2-D130`, `V2-D131`, `V2-D134`, `V2-D135`, `V2-D138`)*:**
  1. **Universal access:** Removes personal ownership, named-role assignments, and artificial approval gates. Any qualified developer or AI agent may pick up and implement any unblocked task in [`ROADMAP_V2.md`](ROADMAP_V2.md) or open GitHub issues based solely on technical prerequisites.
  2. **Decision adoption:** Any contributor may propose a new `V2-D##` decision or supersession in a PR. It takes effect once all required CI checks (`ci.yaml`, `custom-memory-engine.yaml`, including `scripts/plan_status.py --check`) pass, review under `REVIEW.md` completes with all threads resolved, and the PR merges to `main`.
  3. **Cross-workspace contracts:** Single-workspace tasks stay inside their workspace (`INDEPENDENCE_BOUNDARY.md`); cross-workspace changes spanning `core/memory-engine/`, `apps/api/`, and `apps/studio/` are permitted when contract updates (`API_V2.md`, `openapi.json`, `schema.d.ts`) and `app-engine-boundary` integration checks land in the same PR.
  4. **Confirmatory evaluation integrity:** Development and rehearsal runs are open to any contributor; confirmatory `test`-split runs remain strictly gated by `G-TS` (`scripts/check_test_split_gate.py`, `PilotFreeze` hash verification, and reproducible logged artifacts).
  5. **Automated status:** Live metrics (API wiring, migrations, invariants, source packages) are derived automatically via `scripts/plan_status.py` rather than manually maintained markdown tables.

---

## 9. Production Readiness & Architecture Convergence (Next-Stage Decisions)

These five decisions resolve concrete architectural gaps identified in the current codebase to guide the next development stage (`ROADMAP_V2.md` Workstream B):

- **V2-D140 — Public Turn Ingestion & App-to-Engine Semantic Convergence *(implemented)*:** Unified the disconnected fast-API slot path and engine slow lane (`worker/loop.py`). Specifically: (1) migration `039_external_authority_rank.sql` and `api/ingest_handlers.py` preserve authenticated `source.role` (`user`/`system`/`assistant`) into `evidence_role` and `authority_rank` on `external` writes instead of demoting them to `THIRD_PARTY`; (2) public Tier B/C operation `ingest_turn` persists verbatim turns under RLS, commits the `observed` episode, and enqueues `semantic_extraction` when `CME_ENQUEUE_SLOW_LANE=1`; and (3) `apps/api/` retired the hardcoded 3-slot classifier (`memory_slots.py`) and delegates chat turn ingestion over `POST /v1/call` (`ingest_turn`) to the engine slow lane.
- **V2-D141 — Host Production Configuration & Selector Contract Consistency *(implemented)*:** Hardened `host/service.py`, `scripts/run_host.py`, `api/maintain_handlers.py`, `engine/export.py`, and migration `040_export_selector_limit.sql` so production deployments (1) load an explicit `Profile` via `CME_PROFILE` (activating profile source filtering, retention defaults, durable promotion `V2-D70`, and unified `V2-D14` expiry via `facet_expiry_days()`); (2) require a persistent `CME_PROVENANCE_KEY` in non-dev mode (`CME_HOST_DEV_MODE=0`) so opaque provenance handles remain stable across requests and restarts (`T-10`); (3) reconcile the selector cap across `host/`, `export`, `export_snapshot`, and `API_V2.md` to `MAX_SELECTORS = 16` returning `resource_limit` (HTTP 429) and accept structured `exact` / `with_visibility` selectors over HTTP; and (4) document/validate explicit production rate limits (`CME_HOST_RATE_LIMIT_RPS`, warning when disabled outside dev mode).
- **V2-D142 — Embedding Model & Dimension Migration Protocol:** Switching `embedding_model` or vector dimensions must never silently blind dense recall (`engine/hybrid.py` joins strictly on `embedding_model`). Deployments migrating embedders must run an asynchronous re-embedding backfill job into the target vector slot, support dual-model read fallback during cutover, and support configurable/multi-dimension `entity` embeddings (removing the hardcoded `1024`-only limit in `semantic/entities.py`) or fail fast at startup on dimension mismatch.
- **V2-D143 — LLM Provider Resilience & Unified Cost Accounting:** Extend `cost_event` (`036_cost_accounting.sql`) beyond Tier B cognition to record slow-lane extraction and adjudication spend; add per-tenant token/USD budget caps and provider circuit-breaking/backoff policies for sustained 429/5xx outages; preserve the hard invariant that no LLM call ever runs inside an open database transaction (`T-40`).
- **V2-D144 — Production Worker Concurrency, PostgreSQL Reflection Queue & Observability *(implemented)*:** Upgraded `scripts/run_worker.py` and `worker/loop.py` from a single non-reconnecting connection to an async connection pool (`open_worker_pool`) with exponential-backoff reconnect recovery, bounded concurrent multi-tenant execution (`CME_WORKER_CONCURRENCY`), and HTTP `/healthz` + `/metrics` endpoints (`worker/probe.py`); migrated Tier B `ReflectionQueue` (`chronamind_cognition/scheduler.py`) and `WatchJournal` (`chronamind_cognition/contradiction_watcher.py`) off local SQLite onto an isolated PostgreSQL cognition schema (`cme_cognition`, `FOR UPDATE SKIP LOCKED`, refusing engine schemas to preserve `V2-D07`); and added migration `041_operations_telemetry.sql` (`queue_metrics_aggregate`, `erasure_journal_status`, `maintenance_status` with `SECURITY DEFINER` triggers and read-only `SELECT` grants for `CME_RUNTIME_ROLE`) so `/metrics` reports queue depth, dead-letter ratio, erasure-journal lag (`T-48`), and maintenance health without granting `BYPASSRLS` (`T-45`). The counters group custom kinds under `_unknown` and sum signed partial counts so one tenant’s transaction never waits for another tenant’s counter lock. Reflection workers await cost writes off the event loop.

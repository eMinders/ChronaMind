# Code Review Standard

Project-wide review guidelines for pull requests across ChronaMind. Read this file alongside [`CLAUDE.md`](CLAUDE.md) and the workspace-specific guide for the paths touched. Automated review workflows always read this file from the **base branch**, never from the PR head.

| Workspace | Scope | Workspace Guide |
|---|---|---|
| `core/memory-engine/` | Cognitive memory engine, schema, evaluation, `PLAN/V2/` (CPython 3.12) | [`core/memory-engine/CLAUDE.md`](core/memory-engine/CLAUDE.md) |
| `apps/api/` | FastAPI + LangGraph application (CPython 3.14) | [`AGENTS.md`](AGENTS.md) (applies here only) |
| `apps/studio/` | Web interface & Playwright E2E suite (Node 22) | `apps/studio/README.md` |

---

## Severity Levels

| Level | Meaning |
|---|---|
| 🔴 **Important** | A wrong result, lost or leaked row, violated security/isolation/epistemic guarantee, broken contract, or duplicate side effect. Anything that makes a documented invariant or contract false is Important. A latent violation (blocked today by an upstream guard) is still 🔴 when it breaks a stated guarantee — explicitly label it as latent. |
| 🟡 **Nit** | Small, non-blocking improvement: misleading name, missing `raise … from None`, stale comment. Cap at **at most three nits** per review, and stay silent on nits during re-reviews. |
| 🟣 **Pre-existing** | A real defect in untouched code outside this PR's scope. Mention at most once as out of scope (or omit); never let it block the PR. |

Deduplicate findings by root cause: post **one comment per root cause**, never repeated comments for downstream symptoms.

---

## The Evidence Bar

Post a finding only when all six parts are verified directly against the source code:

1. **Location** — exact `path::symbol` or `path:line` in the PR's code.
2. **Triggering condition** — concrete input, state, or sequence that reaches the defect (never speculative "could fail if…").
3. **Wrong behaviour** — exact broken behaviour in project terms (channel, error code, invariant, grant, closure, clock, API contract).
4. **Consequence** — concrete caller, tenant, persistence, or verification impact.
5. **Why existing safeguards miss it** — name the constraint, trigger, guard, or test that should catch it and why it does not.
6. **Correction** — concrete fix (offer a committable suggestion only when applying it completely resolves the defect without needing extra files or tests).

When a claim cannot be verified statically (e.g., requires a live database, migration run, or benchmark), explicitly list it under **Not verified** instead of assuming it passes.

---

## Reachability before severity

For any finding involving a guard — authorization, tenancy, scope isolation, `SECURITY DEFINER`, session GUCs, audits, constraints, or triggers — establish reachability before assigning severity:

1. **Trace from the entry point.** In the memory engine, `Engine.call` (`api/entry.py`) dispatches every operation; in `apps/api/`, FastAPI routes with auth dependencies enter handlers. Helpers are on a path, not at its start.
2. **Identify upstream guards.** Check earlier returns, input validation (`parse_scope`, `authorize_write`), visibility checks (`row_visible`), `CHECK`/exclusion constraints, triggers, and runtime role grants.
3. **Classify explicitly** with a `**Reachability:**` line:
   - `reachable today` — name the concrete caller input and path.
   - `latent` — name the upstream guard that refuses the input first.
   - `unverified` — name the check required to settle it.
4. **Calibrate claims accurately.** A latent violation of a stated guarantee is still 🔴 (defense-in-depth matters), but never describe a latent defect as a live exploit or active data leak.

---

## A consequence is a claim about a constraint

Before claiming data is "silently lost", "corrupted", or "cascaded away", verify what PostgreSQL constraints, foreign keys (such as a restrictive foreign key), `CHECK` rules, triggers, or type validations actually do. A defect that aborts loudly via a restrictive foreign key is still a real bug, but its consequence is an unexpected abort — not silent loss.

---

## How a review proceeds

Work in this order so review depth concentrates on the highest risk:

1. **Orient before judging.** Summarize in two sentences from the code what the change does, which subsystem/contract it affects, and what it replaces.
2. **Rank the files by what they can break** (not by diff size): security/auth guards, schemas & migrations, API dispatch/contracts, core logic, tests, documentation.
3. **Read high-risk files whole**, not just diff hunks — surrounding context determines correctness.
4. **Investigate beyond the diff:**
   - **Callers:** grep every caller of a changed signature, error code, or default.
   - **Siblings & twins:** check write vs. read paths and SQL vs. Python twins (`procedure_shape.py` <-> migration 21, `rls_read_using` <-> migration 11, `LEGAL_LIFECYCLE` <-> migration 7).
   - **Pairs:** verify migrations have matching rollbacks, new tables/functions match `TABLE_GRANTS` and `rls.sql`, API changes update `API_V2.md` or `openapi.json`, and invariant changes update `INVARIANT_LEDGER.md`.
   - **Open PR interactions:** consider merge-order conflicts if shared ledgers or schema files are touched.
5. **Declare the coverage.** State which files were read in full, skimmed, or left unread.

---

## What to look for

- **Correctness:** boundary/empty inputs, retries, idempotency, existing-row edge cases, behavior changes lacking distinguishing tests.
- **Security:** privilege escalation, unpinned `search_path`, GUC-only authorization, missing RLS/grants, token-tier swaps (`MEMORY_ENGINE_TOKEN` vs `MEMORY_ENGINE_USER_TOKEN`), secret or content logging.
- **Integrity and failure:** deferred triggers firing at `COMMIT`, partial transaction state, missing cleanup or error translation (`raise … from None`).
- **Concurrency:** lock ordering, isolation level assumptions, races between background workers and deletions.
- **Performance:** query-in-loop N+1 patterns, unbounded scans, external/LLM I/O held inside open DB transactions.
- **Compatibility and migrations:** breaking API/error-code changes, non-reversible rollbacks, missing OpenAPI/type regeneration.
- **Tests:** verify new tests would actually fail if the bug returned; flag weakened, skipped, or deleted assertions as 🔴.
- **Simplicity:** flag duplicate implementations or single-caller over-abstractions once, non-blocking, when removal materially simplifies the code.

---

## Documents are code here

Planning and contract documents (`PLAN/V2/`, `openapi.json`) are validated by CI scripts:

- Every status claim (`ENFORCED`, wired, verified) must be backed by a real mechanism and test at the cited path (`PLAN/CONTRIBUTING.md` §1.1).
- Binding architectural decisions (`DECISIONS_V2.md`) must not contradict `ARCHITECTURE_V2.md` without noting what they supersede.
- Citations in closure/evidence records must resolve via `core/memory-engine/scripts/check_evidence.py`, and `PLAN/` consistency via `core/memory-engine/scripts/plan_status.py --check`.
- Confirmatory test splits (`G-TS`) remain protected by `core/memory-engine/scripts/check_test_split_gate.py`.

---

## Do not report

- **Anything CI already checks:** lint, format, type-check errors (`ruff`, `pyright`, `actionlint`, `npm run check`), lockfile diffs, or frozen `validation/document_hashes.txt` files.
- **Style or taste preferences** that do not violate project rules or change observable behavior.
- **Pre-existing issues** untouched by the PR (unless severe, mentioned once as out of scope).
- **Issues already fixed** later in the same diff.
- **Generic "missing test" comments** that do not name a concrete untested failure mode.

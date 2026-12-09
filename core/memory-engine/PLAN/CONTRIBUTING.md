# Contributor Workflow (`core/memory-engine/`)

**Scope:** Workflow, branching, review policy, branch protection, and verification rules for `core/memory-engine/`.

> **Open Contribution:** Every unblocked task in [`V2/ROADMAP_V2.md`](V2/ROADMAP_V2.md) and open GitHub issues is open to any qualified developer or AI agent, governed solely by technical prerequisites and verification criteria.

---

## 1. End-to-End Task Workflow

1. **Check Prerequisites:** Confirm in [`V2/ROADMAP_V2.md`](V2/ROADMAP_V2.md) or the GitHub issue that any technical prerequisites are satisfied.
2. **Create a Topic Branch:** Branch from the default branch using a descriptive branch name:
   ```bash
   git checkout -b feat/<scope>-<short-slug>
   # Example: git checkout -b fix/retrieval-closure-cache
   ```
3. **Stay Inside the Boundary ([`INDEPENDENCE_BOUNDARY.md`](INDEPENDENCE_BOUNDARY.md)):**
   - Single-workspace engine tasks modify files inside `core/memory-engine/` (plus `.github/workflows/custom-memory-engine.yaml` for engine CI). Cross-workspace changes spanning `apps/api/` or `apps/studio/` are permitted under `V2-D139` when contract updates (`API_V2.md`, `openapi.json`, `schema.d.ts`) and `app-engine-boundary` checks land in the same PR.
   - Never import from `apps/api/app.*`, `evals.*`, or root `scripts.*`.
   - Never commit personal names or private contributor identifiers inside `core/memory-engine/` files (`validation/mechanical_checks.py` §5 hard check).
4. **Run Local Verification Before Opening a PR:**
   From `core/memory-engine/`:
   ```bash
   uv run --no-sync ruff check src tests research/benchmarks evaluation scripts
   uv run --no-sync ruff format --check src tests research/benchmarks evaluation scripts
   uv run --no-sync pyright
   uv run --no-sync python -m tests.engine_source_identity
   md5sum -c validation/document_hashes.txt
   python3 validation/mechanical_checks.py \
     Graduation_Project_Proposal.md \
     Methodology_and_Consistency_Checklist.md \
     CHANGELOG.md
   diff <(python3 validation/cp_bounds.py) validation/cp_bounds.output.txt
   uv run --no-sync python scripts/check_statistics.py
   uv run --no-sync python scripts/plan_status.py --check
   uv run --no-sync pytest -q -m 'not integration'    # seconds, no database
   uv run --env-file .env pytest -q -n auto           # full suite against compose PostgreSQL
   ```
5. **Open a Pull Request:**
   - Title format: `type(scope): <Short imperative summary> (Refs #<issue_number>)`
   - Reference the GitHub issue with `Refs #<issue_number>` and close it once all acceptance criteria are verified. Avoid auto-closing keywords (`closes`, `fixes`, `resolves`) on partial PRs.
   - Include concrete verification evidence (commands run and results) in the PR body.

### 1.1 Review Policy

Every change to the engine — code, schema, migration, specification, or architectural decision — is reviewed against `REVIEW.md` and `core/memory-engine/CLAUDE.md` before merge (`V2-D57`, `V2-D85`). No human approval is fabricated to satisfy branch protection.

Review requirements per pull request (a green CI run alone is not sufficient):

1. **Read the code, not just the description.** Verify acceptance criteria against the implementation and tests directly.
2. **Probe real assumptions.** For schema or security changes, check the restricted runtime role, `search_path` pinning, cross-tenant references, deferred triggers, and SQL/Python twins. Confirm every guard has a control test that fails without it.
3. **Check merge interactions.** If multiple branches touch shared ledgers or schema files, inspect the merged result rather than only the isolated diff.
4. **Never weaken guarantees.** Tests may be adapted to intentional contract changes, never deleted, skipped, or loosened to force green CI.
5. **State remaining gaps explicitly.** If an issue is only partially satisfied, leave it open and record what remains.
6. **Record binding decisions cleanly.** Put architectural decisions in [`V2/DECISIONS_V2.md`](V2/DECISIONS_V2.md) and invariant enforcement updates in [`V2/INVARIANT_LEDGER.md`](V2/INVARIANT_LEDGER.md).

The automated review procedure lives in `.claude/skills/review-pr/SKILL.md`, repository review rules in `REVIEW.md`, and engine context in `core/memory-engine/CLAUDE.md` (verified by `tests/test_claude_integration.py` and `scripts/check_evidence.py`).

### 1.2 Branch Protection on `main`

`main` is protected with GitHub Actions status checks bound to `app_id: 15368`:

| Setting | Value | Why |
|---|---|---|
| Required status checks | `changes`, `static`, `verify`, `default-install`, `deploy-smoke` (from `custom-memory-engine.yaml`) and `checks`, `workflows`, `app-engine-boundary` (from `ci.yaml`) | Covers engine static/integration/deployment gates, API workspace checks, app-to-engine boundary integration, and workflow linting (`actionlint`). `dual-profile` runs as an advisory proof of domain-independence. |
| Require branches to be up to date | **on** (`strict: true`) | Ensures checks evaluate the merged state against current `main`. |
| Required approving reviews | **none** | Automated review + deterministic CI checks gate merges without fabricated approvals (`V2-D57`). |
| Require conversation resolution | **on** | Every review finding must be resolved or recorded before merge. |
| Require linear history | **off** | Merge and squash commits are both permitted. |
| Allow force pushes / deletions | **off** | Preserves commit and tag auditability. |
| Enforce for administrators | **off** | Allows emergency hotfixes while still running all checks. |

**Why required checks never hang on unrelated PRs:** Neither `custom-memory-engine.yaml` nor `ci.yaml` uses a trigger-level `paths:` filter on `pull_request` (which would leave required checks permanently pending). Instead, lightweight change-detection jobs (`changes` and `ci-changes`, via `.github/actions/detect-changes`) compute affected scopes and gate downstream jobs with job-level `if:` expressions. GitHub treats jobs skipped via job-level `if:` as passing. Non-PR events (`push`, `workflow_dispatch`) and diff failures always fail open and run every job.

### 1.3 Repository Security Settings

| Setting | Value | Why |
|---|---|---|
| Secret scanning + push protection | **on** | Prevents accidental credential commits before merge. |
| Dependabot alerts + security updates | **on** | Flags vulnerable lockfile entries automatically (`.github/dependabot.yml`). |
| Actions: allowed actions | **selected**: GitHub-owned, plus `astral-sh/setup-uv`, `anthropics/claude-code-action`, `oven-sh/setup-bun` | Supply-chain least privilege; adding a new third-party action requires updating the repository allow list. |
| Actions: require SHA pinning | **on** | Enforced across all `.github/workflows/*.y*ml` and `.github/actions/*/action.yml` files (`tests/test_ci_workflow.py`). |
| Default `GITHUB_TOKEN` permissions | `contents: read`; cannot approve PRs | Workflows declare narrower or elevated permissions explicitly only where needed. |
| Delete head branches on merge | **on** | Keeps branch history tidy. |

---

## 2. Engineering & Evaluation Integrity Rules

- **No premature experimental claims:** Do not write phrases implying untested hypotheses passed (`"results show"`, `"outperforms"`, `"p < 0.05"`) in specifications or comments (`validation/mechanical_checks.py` §6).
- **Test-split protection (`G-TS`, `V2-D42`):** Use development splits for debugging, tuning, and rehearsals. Confirmatory test splits (`splits/*.yaml`) are protected by `scripts/check_test_split_gate.py` and `evaluation/harness/split_gate.authorize_confirmatory_run`.
- **Keep code and contracts synchronized:** When adding or changing an API operation, migration, or invariant, update `API_V2.md`, `INVARIANT_LEDGER.md`, or `src/custom_memory_engine/schema/README.md` in the same PR and verify with `uv run --no-sync python scripts/plan_status.py --check`.
- **Proposing new architectural decisions (`V2-D139`):** Any contributor may add or supersede a `V2-D##` entry in [`V2/DECISIONS_V2.md`](V2/DECISIONS_V2.md) via PR; it becomes binding once all required CI checks pass, review under `REVIEW.md` completes with all threads resolved, and the PR merges to `main`.

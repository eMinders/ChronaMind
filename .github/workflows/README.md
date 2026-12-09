# GitHub Actions Workflows & Composite Actions

All workflows follow repository security rules enforced by `core/memory-engine/tests/test_ci_workflow.py` and `core/memory-engine/tests/test_claude_integration.py`:
- Every external action is pinned to a 40-character commit SHA and every container image to a `sha256:` digest.
- Every `actions/checkout` sets `persist-credentials: false`.
- Default `GITHUB_TOKEN` permissions are `contents: read`; write permissions are requested only where strictly required.
- Required branch-protection workflows never use a trigger-level `paths:` filter on `pull_request` (skipped workflows never report and would hang PRs). Instead, lightweight change-detection jobs skip unaffected jobs via job-level `if:` so skipped jobs report success.

## Shared Composite Actions (`.github/actions/`)

| Action | Purpose |
| --- | --- |
| [`detect-changes`](../actions/detect-changes/action.yml) | Computes changed scopes (`api`, `engine`, `studio`, `workflows`) from `git diff --name-only "$BASE...$HEAD"` using a blobless sparse checkout; fails open (all `true`) on non-PR events or diff errors. |
| [`setup-cme`](../actions/setup-cme/action.yml) | Installs pinned `uv` (`0.13.7`), caches on `core/memory-engine/uv.lock`, and runs `uv sync --frozen` with optional extras. |
| [`setup-api`](../actions/setup-api/action.yml) | Installs pinned `uv` (`0.13.7`), caches on `apps/api/uv.lock` (or caller-provided globs), and runs `uv sync --locked --all-extras --all-groups --project apps/api`. |
| [`prepare-pg`](../actions/prepare-pg/action.yml) | Installs `vector`, `btree_gist`, and `pg_trgm` in `public` and turns off durability (`fsync`, `synchronous_commit`, `full_page_writes`) on disposable CI PostgreSQL containers. |

## Workflows (`.github/workflows/`)

| Workflow | Trigger | Jobs & Scope |
| --- | --- | --- |
| [`ci.yaml`](ci.yaml) | `pull_request`, `push` (`main`), `workflow_dispatch` | `ci-changes` -> `checks` (API lint/format/pyright/pytest), `app-engine-boundary` (API + real engine host + Postgres integration), `workflows` (`actionlint` over all workflows and composite actions). |
| [`custom-memory-engine.yaml`](custom-memory-engine.yaml) | `pull_request`, `push` (`main`, engine/workflow paths), `workflow_dispatch` | `changes` -> `static` (ruff, pyright, source identity, research/plan checks), `verify` (channel-integrity gates, parallel Postgres integration tests, bitemporal SQL), `default-install` (no-extras pytest), `dual-profile` (advisory single-schema dual-profile parity + RLS isolation), `deploy-smoke` (`deploy/ci_smoke.sh`). |
| [`web.yaml`](web.yaml) | `pull_request`, `push` (`main`, studio/OpenAPI paths), `workflow_dispatch` | `web-changes` -> `web` (`apps/studio` typecheck, lint, format, unit tests, OpenAPI type consistency, Playwright E2E against mock build). |
| [`app-image.yaml`](app-image.yaml) | `pull_request`/`push` (`main`) on API Dockerfile/source paths, `workflow_dispatch` | `image`: builds `apps/api/Dockerfile`, verifies app import, verifies unprivileged `appuser` cannot write application code. |
| [`deploy.yaml`](deploy.yaml) | `workflow_dispatch` | `build-and-push`: manual production image build and optional Docker Hub push when `DOCKER_USERNAME`/`DOCKER_PASSWORD` secrets are configured. |
| [`claude-code-review.yml`](claude-code-review.yml) | `pull_request` (non-draft, same-repo, non-Dependabot) | `claude-review`: advisory automated PR review using `.claude/skills/review-pr/SKILL.md` read from the trusted base branch. Controlled by `CLAUDE_CODE_ENABLED`, `CLAUDE_REVIEW_MODE`, `CLAUDE_REVIEW_PAUSED_UNTIL`, and `CLAUDE_REVIEW_MODEL` repository variables. |
| [`claude.yml`](claude.yml) | `issue_comment`, `pull_request_review_comment`, `pull_request_review` | `claude` (`@chronamind` interactive assistant) and `review` (`@claude review` on-demand PR review), restricted to `OWNER`/`MEMBER`/`COLLABORATOR` and gated on `CLAUDE_CODE_ENABLED == 'true'`. |

## Automated Review Controls

- **Base-branch standard:** `claude-code-review.yml` checks out the base branch at the workspace root and the PR head in `./pr-head`, copying `REVIEW.md`, `CLAUDE.md`, `AGENTS.md`, `core/memory-engine/CLAUDE.md`, and `.claude/` from base so a PR cannot weaken the review rules applied to it.
- **Cost & tier gate (`.github/scripts/review_gate.py`):** Runs before minting a model token to determine review tier (`first review`, `re-review`, `unknown`) from PR history and skip tree-unchanged pushes (`no_reviewable_changes`).
- **Thread resolution (`.github/scripts/resolve_threads.py`):** The reviewer never calls `resolveReviewThread` directly; it lists verified thread IDs in a summary marker, and the job's own token resolves only threads authored by `claude[bot]` (`contents: write` is granted solely for this GraphQL mutation while git push/commit/merge and REST write verbs remain denied).
- **Verifying the reviewer:** A green check only confirms the workflow executed, not that the reviewer catches defects. After changing `REVIEW.md`, `.claude/skills/review-pr/SKILL.md`, or `claude-code-review.yml`, verify against a throwaway PR with a planted defect (e.g., a removed trigger guard or `assemble` bypass) and confirm an inline finding is posted.

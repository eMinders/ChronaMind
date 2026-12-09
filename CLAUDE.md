# ChronaMind — Repository Guide

ChronaMind is a monorepo with three independent workspaces that have separate runtimes, linters, lockfiles, and CI jobs. Always identify which workspace you are editing before running commands or applying rules.

| Workspace | Scope | Guide | Runtime | Local verification |
|---|---|---|---|---|
| `core/memory-engine/**` | Cognitive memory engine, schema, evaluation, `PLAN/V2` | [`core/memory-engine/CLAUDE.md`](core/memory-engine/CLAUDE.md) | CPython **3.12** (`core/memory-engine/.python-version`) | Engine commands below |
| `apps/api/**` | FastAPI + LangGraph application (`app/`, `evals/`, `alembic/`, `docs/`) | [`AGENTS.md`](AGENTS.md) (applies to `apps/api/` only) | CPython **3.14** (`apps/api/.python-version`) | `make check` |
| `apps/studio/**` | Web interface and Playwright E2E suite | `apps/studio/README.md` | Node **22** LTS (`apps/studio/.nvmrc`) | `cd apps/studio && npm run check` |
| `.github/**` | Workflows, composite actions, review scripts | [`core/memory-engine/PLAN/CONTRIBUTING.md`](core/memory-engine/PLAN/CONTRIBUTING.md) §1.2–1.3 | — | `actionlint` + `tests/test_ci_workflow.py` |
| `CLAUDE.md`, `REVIEW.md`, `.claude/**` | AI instructions, review rules, skills | This file + [`REVIEW.md`](REVIEW.md) | — | `tests/test_claude_integration.py` |

`core/memory-engine/` is deliberately excluded from the root/API Ruff, Pyright, and pytest configs. Never run the API toolchain on `core/memory-engine/`; always use each workspace's own pinned environment.

## Quick Verification Commands

```bash
# FastAPI application (apps/api/)
make dev          # dev server on :8000
make migrate      # Alembic to head
make check        # ruff check + format-check + pyright + pytest

# Memory engine (core/memory-engine/)
cd core/memory-engine
uv run --no-sync pytest -q -m 'not integration'    # fast unit suite (no DB)
uv run --no-sync ruff check src tests research/benchmarks evaluation scripts
uv run --no-sync pyright
uv run --no-sync python scripts/plan_status.py --check
docker compose --env-file .env -p cme-verify up -d --wait
uv run --env-file .env pytest -q -n auto           # full integration suite

# Web interface (apps/studio/)
cd apps/studio && npm run check
```

## Authoritative Sources

1. **Code and tests are ground truth.** When prose disagrees with executable contracts (`api/contract.py`, `schema/migrate.py`, tests), treat the stale doc as a defect and update it.
2. **`core/memory-engine/PLAN/V2/`** holds the canonical engine architecture (`ARCHITECTURE_V2.md`), decisions (`DECISIONS_V2.md`), API contract (`API_V2.md`), invariant ledger (`INVARIANT_LEDGER.md`), and open roadmap (`ROADMAP_V2.md`).
3. **Frozen research records** (`Graduation_Project_Proposal.md`, `Methodology_and_Consistency_Checklist.md`, `CHANGELOG.md`) are checksum-bound (`validation/document_hashes.txt`); never modify them to make a check pass.
4. **Open contribution (`V2-D139`).** Any qualified developer or AI agent may pick up and implement any unblocked task based solely on technical prerequisites and verification criteria.

## Repository-Wide Rules

- **Preserve workspace boundaries.** `apps/api/` communicates with `core/memory-engine/` exclusively over HTTP (`POST {MEMORY_ENGINE_URL}/v1/call`), never via Python imports (`V2-D93`).
- **Keep engine tokens separated.** `MEMORY_ENGINE_TOKEN` (Tier B) is for agent read/write only; `MEMORY_ENGINE_USER_TOKEN` (Tier C) is exclusively for `/api/v1/memory/*` inspector routes (`apps/api/docs/memory.md`). Never swap them or pass user-supplied principals.
- **Never weaken tests or edit shipped migrations.** Adapt tests to intentional contract changes rather than deleting or loosening assertions. Shipped SQL migrations are append-only and checksum-bound; corrections belong in a new migration.
- **Never commit or inspect secrets.** `.env*` files are gitignored; `.claude/settings.json` denies reading them.
- **Commits and PRs.** Use `type(scope): summary` (e.g. `feat(memory): ... (Refs #<issue>)`). Reference issues with `Refs #<n>` and include concrete verification commands/results. Every required CI check must pass before merge.
- **Code review.** Automated and manual PR reviews follow [`REVIEW.md`](REVIEW.md) and workspace guides (`.github/workflows/README.md`).

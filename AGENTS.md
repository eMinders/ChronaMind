# AI Agent Guide — FastAPI Application (`apps/api/`)

> **Scope.** This guide governs **only** `apps/api/` (`apps/api/app/`, `apps/api/evals/`, `apps/api/alembic/`, `apps/api/docs/`, `apps/api/tests/`) running on CPython **3.14** (`apps/api/pyproject.toml`, `apps/api/uv.lock`).
> It does **not** apply to `core/memory-engine/` (CPython 3.12, separate toolchain and guide in [`core/memory-engine/CLAUDE.md`](core/memory-engine/CLAUDE.md)) or `apps/studio/` (Node 22).

## Overview & Structure

`apps/api/` is the async FastAPI + LangGraph application backed by PostgreSQL + pgvector, Langfuse tracing, JWT session auth, slowapi rate limiting, and Prometheus metrics.

```text
apps/api/app/        # FastAPI routes, LangGraph workflows, services, SQLModel ORM models, schemas
apps/api/alembic/    # Alembic database migrations
apps/api/evals/      # LLM evaluations (Langfuse traces + custom markdown metrics)
apps/api/docs/       # API documentation and exported OpenAPI schema (docs/api/openapi.json)
apps/api/tests/      # Unit, integration, and live boundary test suites
```

## Essential Commands

Run from the repository root:

```bash
make dev            # Hot-reload dev server (port 8000)
make check          # Full CI gate: ruff check + ruff format --check + pyright + pytest
make lint           # ruff check
make format         # ruff format
make typecheck      # pyright (standard mode)
make test           # Unit test suite (no external services needed)
make migrate        # Apply Alembic migrations to head
make eval-quick     # Run LLM evaluations with default settings
```

After changing any FastAPI route or Pydantic response model, refresh the OpenAPI contract (CI fails if stale and `apps/studio/` generates TypeScript types from it):

```bash
uv run --project apps/api python apps/api/scripts/export_openapi.py
```

## Memory Engine Integration (HTTP Only)

Long-term memory lives in `core/memory-engine/` and is reached **only** over `POST {MEMORY_ENGINE_URL}/v1/call` (`apps/api/app/services/memory_engine.py`, `V2-D93`). Never import `core/memory-engine/` or retired `mem0ai` packages in `apps/api/`. Full reference: [`apps/api/docs/memory.md`](apps/api/docs/memory.md).

**Two delegating tokens, two clients — never swap (`V2-D120`, `T-42`):**

| Env Var | Tier | Client | Allowed Callers |
| --- | --- | --- | --- |
| `MEMORY_ENGINE_TOKEN` | B | `memory_engine` | Agent graph only (`search()` before reply, `add()` after reply) |
| `MEMORY_ENGINE_USER_TOKEN` | C | `memory_inspector` | `/api/v1/memory/*` routes only (`apps/api/app/api/v1/memory.py`) |

- **Never** pass the Tier C token or `memory_inspector` into any agent node or tool (`apps/api/tests/test_memory_inspector_client.py` enforces this).
- Always derive `principal` strictly as `str(user.id)` from `get_current_user`; never accept a principal or tier from request input.
- An empty `MEMORY_ENGINE_USER_TOKEN` disables inspector routes (`503 inspector_not_configured`) without affecting agent memory.
- Never cache plaintext memory content locally (`V2-D116`) and never commit real tokens (keep `.env.example` values empty).

## Coding & Architecture Standards

- **Async & typing:** Use `async def` for all I/O and database access (SQLModel + `asyncpg`, LangGraph `AsyncPostgresSaver`). Add explicit type hints and Pydantic v2 models on all endpoints and service interfaces; everything must pass `make typecheck`.
- **Imports:** Keep imports at the top of the file. Guarded optional-dependency imports inside `TYPE_CHECKING`/`try` blocks are permitted only when an extra is optional (e.g., `app/core/cache.py`, `app/core/middleware.py`, `app/services/llm/router.py`), with `# pyright: ignore[reportMissingImports]`.
- **Error handling:** Validate preconditions early with guard clauses and early returns; raise `HTTPException` with explicit status codes for expected client errors.
- **Rate limiting & auth:** Add `@limiter.limit(settings.RATE_LIMIT_ENDPOINTS[...])` to every **new** route (four legacy `app/api/v1/auth.py` session routes intentionally predate this rule). Use dependency injection (`get_current_user` / `get_current_session`) for protected routes.
- **Structured logging:** Use `structlog` with `lowercase_with_underscores` event names and kwargs only — no f-strings in event names. Use `logger.exception()` for caught exceptions to preserve tracebacks. Never log secrets or memory content.
- **Retries, tracing & caching:** Use `tenacity` with exponential backoff for retries. Attach Langfuse `CallbackHandler` to all LLM/LangGraph operations. Cache only successful responses with appropriate TTLs — never cache errors.
- **Console output:** Use `rich` for CLI progress, tables, and formatted output.

## Before Finishing a Change

1. Read surrounding modules and match existing patterns before editing.
2. Run `make check` and confirm zero lint, format, pyright, or test failures.
3. If routes or schemas changed, re-export `apps/api/docs/api/openapi.json` and check `apps/studio/` compatibility if applicable.

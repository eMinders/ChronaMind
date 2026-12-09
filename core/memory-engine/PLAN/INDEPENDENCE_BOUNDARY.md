# Independence Boundary (`core/memory-engine/` vs. Root `apps/api/app/`)

**Authority:** Implements `D-ARCH` (**Option C — Hybrid Architecture**, [`../reference/ARCHITECTURE_DECISION_MATRIX.md`](../reference/ARCHITECTURE_DECISION_MATRIX.md)).

---

## 0. Consolidated Engine Workspace

All specifications, benchmarks, evaluation harnesses, and Custom Memory Engine implementation components live inside the dedicated workspace directory **`core/memory-engine/`**.

Isolation from root `apps/api/app/` is unchanged: independent `core/memory-engine/pyproject.toml` and `uv.lock`, no imports from `app`, `evals`, or root `scripts`, separate database/credentials (`CME_*`), and no edits to product runtime/configuration. A dedicated `.github/workflows/custom-memory-engine.yaml` verifies this workspace and reference-document consistency, scoped to `core/memory-engine/**`.

## 1. Core Principle

`core/memory-engine/` is a **self-contained research and engineering workspace** within the ChronaMind repository. It shares Git history with the FastAPI/LangGraph application (`apps/api/app/`), but maintains **strict code, dependency, database, and runtime isolation** so that engine invariants and experiments are never confounded by the application's middleware, prompts, or transport layer.

---

## 2. File & Directory Boundary

- **Allowed workspace:** All memory engine code, SQL schemas, migrations, benchmark adapters, evaluation scripts, tests, and reports **MUST** reside inside `core/memory-engine/`.
- **Prohibited modifications:** Engine tasks **MUST NOT** modify files under `apps/api/app/`, `apps/api/evals/`, `apps/api/scripts/`, `apps/api/alembic/`, or root configuration files (`Makefile`, `docker-compose.yml`), except where an explicit cross-boundary contract change updates the engine HTTP client or `.github/workflows/custom-memory-engine.yaml` (see §4).
- **Root documentation:** Application documentation outside `core/memory-engine/` applies only to `apps/api/app/` and is non-normative for the engine.

---

## 3. Code, Package, & Database Isolation

### 3.1 Zero Cross-Imports
- Python modules inside `core/memory-engine/` **MUST NOT** import from `app.*`, `evals.*`, or root `scripts.*`.
- `apps/api/app/` modules **MUST NOT** import directly from `custom_memory_engine.*`; the application communicates with the engine exclusively over HTTP (`POST {MEMORY_ENGINE_URL}/v1/call`, `V2-D93`).
- Enforced by automated boundary tests (`tests/test_boundaries.py` in `core/memory-engine/` and `apps/api/tests/test_memory_engine_boundary.py`).

### 3.2 Independent Dependency Manifest (`core/memory-engine/pyproject.toml`)
- `core/memory-engine/` manages its own `pyproject.toml` and `uv.lock` on CPython 3.12 (separate from `apps/api/` on CPython 3.14).
- Engine (`src/custom_memory_engine/`) and harness (`evaluation/`) dependencies are governed by [`V2/ARCHITECTURE_V2.md`](V2/ARCHITECTURE_V2.md) (e.g., `psycopg[binary,pool]`, `pgvector`, `pydantic`, `numpy`, `scipy`, `pandas`, `tenacity`, `pytest`).
- `mem0ai` may be installed only as an optional dependency group (`baselines`) and imported **exclusively** inside the `B3` baseline adapter (`core/memory-engine/evaluation/baselines/b3_mem0.py`), never inside `core/memory-engine/src/custom_memory_engine/`.

### 3.3 Dedicated PostgreSQL Instance & Credentials
- `core/memory-engine/compose.yaml` provisions an isolated PostgreSQL instance (default host port `5433` to avoid colliding with the application's `5432`) with `pgvector`, `pg_trgm`, and `btree_gist` enabled.
- `core/memory-engine/.env.example` defines `CME_DATABASE_URL`, `CME_TEST_DATABASE_URL`, `CME_PROVENANCE_KEY`, and `CME_LLM_*` credentials, separate from `apps/api/` `.env.*` files.

---

## 4. Continuous Integration Boundary

- The memory engine uses `.github/workflows/custom-memory-engine.yaml` with **no trigger-level `paths:` filter on `pull_request`** (so required checks never hang as pending on non-engine PRs; a `changes` job gates `static`, `verify`, `default-install`, and `deploy-smoke`).
- This workflow runs:
  1. `ruff check`, `ruff format --check`, and `pyright` across `core/memory-engine/`
  2. `python -m tests.engine_source_identity`, `md5sum -c validation/document_hashes.txt`, `validation/mechanical_checks.py`, `validation/cp_bounds.py` diff, `scripts/check_statistics.py`, and `scripts/plan_status.py --check` (`static`)
  3. `psql -v ON_ERROR_STOP=1 -f validation/bitemporal_checks.sql` and the PostgreSQL integration suite (`verify`), no-extras tests (`default-install`), and `deploy/ci_smoke.sh` including `scripts/verify_deploy_artifacts.py` (`deploy-smoke`)
- It does **not** alter or depend on `.github/workflows/ci.yaml` for the FastAPI application.

# ChronaMind Live Demo Stack

One-command local stack for running the FastAPI + LangGraph app together with the ChronaMind memory engine host and both PostgreSQL databases.

## Prerequisites

1. **API application environment** (CPython 3.14). From the repository root, run
   ```bash
   uv sync --locked --project apps/api
   ```
2. **Memory engine environment** (CPython 3.12, with the `host` extra):
   ```bash
   cd core/memory-engine && uv sync --locked --extra host
   ```
3. **Docker** (running daemon; starts the isolated `engine-db` and `app-db` `pgvector` containers).
4. For a custom chat gateway, set `DEFAULT_PROVIDER` and `DEFAULT_LLM_MODEL` in `tools/demo/.env.demo`. Use `OPENAI_BASE_URL` (including `/v1`) with `OPENAI_API_KEY`, or `ANTHROPIC_BASE_URL` (the gateway root) with `ANTHROPIC_API_KEY`. Set `LLM_STREAMING=false` for a gateway that returns complete replies only. For Docker Compose, place the same settings in `.env.development` or the selected environment file.

   **LLM provider credentials** in `.env.development`, `.env`, or your shell environment (for example `OPENROUTER_API_KEY` + `DEFAULT_PROVIDER=openrouter`, or `OPENAI_API_KEY`) so chat turns and the semantic slot classifier can call a model.

## Commands

Run all commands from the repository root:

```bash
# 1. Start engine DB, engine host (:8100), app DB, and app (:8000)
uv run --project apps/api python tools/demo/up.py

# 2. Prove the memory path end-to-end (register -> Berlin -> Paris -> single Paris fact)
uv run --project apps/api python tools/demo/check.py

# 3. Stop app, engine host, and DB containers (keeps volumes and .env.demo keys)
uv run --project apps/api python tools/demo/down.py
```

To remove the Docker database volumes, generated `.env.demo`, and `.state/` completely:

```bash
uv run --project apps/api python tools/demo/down.py --wipe
```

## Layla's memory scenario

With the demo stack running, seed Layla. Studio's memory detail drawer (WEB-07, #293) opens the printed link
after signing in as `layla.demo@example.com`.

```bash
uv run --project apps/api python tools/demo/seed.py
```

Set `DEMO_SEED_PASSWORD` in the command's environment to choose the password. Otherwise seed generates a password,
saves it under the gitignored `tools/demo/.state/` directory, and prints it on first successful registration or
recovery of that registration. Keep the state directory private. The link contains an artifact ID. It still requires
Layla's user credentials for the application's detail route.

Seed uses the demo writer token and deterministic episode and claim keys. It writes two residence statements and
three other turns with explicit classifications, so no model is needed. The old residence stays in Conversation
record. The engine provides Layla's held claim by ID until she confirms it or denies it. Repeated seed runs and
interrupted writes reuse the local generation, and seed prints a link only while a fresh detail read shows it is
contested. If loss of local state makes an existing account ambiguous, run reset before seeding.

To erase Layla's scenario and prepare a fresh run:

```bash
uv run --project apps/api python tools/demo/reset.py
uv run --project apps/api python tools/demo/seed.py
```

Reset authenticates as Layla and calls the app's Forget endpoint. It prints the deletion counts and four checks.
An unsuccessful or unverified reset keeps the current generation blocked until a successful retry. Start a new
generation by completing reset before re-running seed. Both commands serialize against the same local state and
are intended for the disposable demo stack. Run both commands from one checkout while Layla has no chat or browser Forget request in flight. The seed and reset
commands expect the standard demo addresses and the app's default HS256 user token signer.

## Ports and State

- App API: `http://127.0.0.1:8000` (`/health`)
- Engine host: `http://127.0.0.1:8100` (`/healthz`, lexical-only; no local model files needed)
- Engine DB / App DB: `127.0.0.1:5441` / `127.0.0.1:5442` (Docker Compose project `chronamind-demo`)
- Generated secrets (`MEMORY_ENGINE_TOKEN`, `MEMORY_ENGINE_USER_TOKEN`, `CME_PROVENANCE_KEY`, `CME_DELETION_RECEIPT_KEY`, `JWT_SECRET_KEY`, DB credentials) are written once to `tools/demo/.env.demo` and reused across `down.py` / `up.py` cycles until `down.py --wipe`.
- Runtime PIDs, Docker Compose manifest, and logs live in `tools/demo/.state/`. Both `.env.demo` and `.state/` are gitignored by `tools/demo/.gitignore`.

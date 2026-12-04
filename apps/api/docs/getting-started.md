# Getting Started

## Prerequisites

- Python 3.14+ (uv installs it from `.python-version`)
- [uv](https://docs.astral.sh/uv/) — see the [installation guide](https://docs.astral.sh/uv/getting-started/installation/)
- Docker + Docker Compose (recommended for local dev)
- OpenAI API key
- Langfuse account (optional — set `LANGFUSE_TRACING_ENABLED=false` to skip)

## Option A: Automated One-Command Setup (Fastest for Contributors)

Runs dependency syncing via `uv`, configures `.env.development`, starts PostgreSQL + `pgvector`, applies migrations, and launches the server:

- **Windows**:
  ```powershell
  .\setup.ps1
  ```
- **Linux / macOS**:
  ```bash
  chmod +x setup.sh && ./setup.sh
  ```
- **Cross-platform**:
  ```bash
  uv run --project apps/api python apps/api/scripts/setup.py
  ```

## Option B: Docker Stack

The fastest way to get running. One command starts the API and PostgreSQL with pgvector.

```bash
git clone <repo-url> my-agent
cd my-agent

# Copy and fill in your env file
cp .env.example .env.development
# Required: OPENAI_API_KEY, JWT_SECRET_KEY
# Optional: LANGFUSE_* keys (or set LANGFUSE_TRACING_ENABLED=false)

make install       # installs Python deps + pre-commit hooks
make docker-up     # starts API (port 8000) + PostgreSQL
make docker-migrate # runs Alembic migrations inside the app container
```

Open [http://localhost:8000/docs](http://localhost:8000/docs).

## Option C: Local Python (Manual)

```bash
git clone <repo-url> my-agent
cd my-agent

cp .env.example .env.development
# Fill in: OPENAI_API_KEY, JWT_SECRET_KEY, POSTGRES_* (point to your DB)

make install       # installs deps + pre-commit hooks
make migrate       # creates tables via Alembic
make dev           # starts server with hot reload on port 8000
```

## Your first API call

### 1. Register a user

```bash
curl -X POST http://localhost:8000/api/v1/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email": "you@example.com", "password": "Secret123!", "username": "you"}'  # pragma: allowlist secret
```

Returns a `user_id` and a JWT token.

### 2. Create a session

```bash
curl -X POST http://localhost:8000/api/v1/auth/session \
  -H "Authorization: Bearer <token from step 1>"
```

Returns a `session_id` and a session-scoped JWT.

### 3. Chat

```bash
curl -X POST http://localhost:8000/api/v1/chatbot/chat \
  -H "Authorization: Bearer <session token>" \
  -H "Content-Type: application/json" \
  -d '{"messages": [{"role": "user", "content": "Hello!"}]}'
```

Or use the streaming endpoint for real-time responses:

```bash
curl -X POST http://localhost:8000/api/v1/chatbot/chat/stream \
  -H "Authorization: Bearer <session token>" \
  -H "Content-Type: application/json" \
  -d '{"messages": [{"role": "user", "content": "Hello!"}]}'
```

Each SSE `data` frame contains JSON. Append `content` while `done` is false. The final frame has `done: true`. A successful stream ends with empty `content`. A failed stream includes `error: "chat_stream_failed"` and a short message safe to display.

## Customising the agent

The parts you'll most likely change:

| What | Where |
|---|---|
| Agent personality & instructions | `apps/api/app/core/prompts/system.md` |
| Available tools | `apps/api/app/core/langgraph/tools.py` |
| LLM models & fallback order | `apps/api/app/services/llm.py` → `LLMRegistry.LLMS` |
| Memory collection name | `LONG_TERM_MEMORY_COLLECTION_NAME` in `.env` |

## Running pre-commit hooks

Hooks run automatically on `git commit`. To run manually:

```bash
make pre-commit
```

Hooks include: trailing whitespace, YAML/TOML/JSON validation, secret detection, ruff lint + format.

## Troubleshooting

**Database connection error on startup**
Make sure PostgreSQL is running and `POSTGRES_*` vars in your `.env` match. With Docker: `make docker-up` handles this (including migrations).

**`could not translate host name "db"`**
`POSTGRES_HOST=db` only resolves *inside* the Docker network (it's the Compose
service name). If you run a command on your host (e.g. `make migrate` or `make dev`
in the local-Python flow), set `POSTGRES_HOST=localhost` instead — the DB's port is
published to the host via `docker-compose.yml`. Inside the container, keep `db`.

**`detect-secrets` blocking a commit**
If it's a false positive, add `# pragma: allowlist secret` to the end of the flagged line.

**Langfuse errors**
Set `LANGFUSE_TRACING_ENABLED=false` in your `.env` to disable tracing entirely during development.

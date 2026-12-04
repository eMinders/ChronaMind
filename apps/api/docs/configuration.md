# Configuration

All configuration is read from environment variables. Use `.env.development`, `.env.staging`, or `.env.production` — the app loads the right file based on the `APP_ENV` variable.

Copy `.env.example` to get started:

```bash
cp .env.example .env.development
```

---

## Application

| Variable | Default | Description |
| --- | --- | --- |
| `APP_ENV` | `development` | Environment: `development`, `staging`, `production`, `test` |
| `PROJECT_NAME` | `FastAPI LangGraph Template` | Displayed in API docs and logs |
| `VERSION` | `1.0.0` | API version |
| `DEBUG` | `false` | Enables debug logging and profiling middleware |
| `API_V1_STR` | `/api/v1` | API prefix |
| `ALLOWED_ORIGINS` | `*` | Comma-separated CORS origins |

---

## LLM

| Variable | Default | Required | Description |
| --- | --- | --- | --- |
| `DEFAULT_PROVIDER` | `openai` | No | Use `openai` for Chat Completions or `anthropic` for Messages |
| `OPENAI_API_KEY` | — | For OpenAI | OpenAI or OpenAI-compatible API key |
| `OPENAI_BASE_URL` | *(empty)* | No | Custom OpenAI-compatible `/chat/completions` base URL |
| `ANTHROPIC_API_KEY` | *(empty)* | For Anthropic | Anthropic Messages API key |
| `ANTHROPIC_BASE_URL` | *(empty)* | No | Gateway root, including any proxy prefix. The SDK appends `/v1/messages` |
| `DEFAULT_LLM_MODEL` | `gpt-5.6-luna` | No | Starting model — see [LLM Service](llm-service.md) for fallback order |
| `DEFAULT_LLM_TEMPERATURE` | `0.2` | No | Temperature for chat completions |
| `MAX_TOKENS` | `2000` | No | Max tokens per LLM response |
| `MAX_LLM_CALL_RETRIES` | `3` | No | Retries per model before switching to fallback |
| `LLM_REQUEST_TIMEOUT` | `20` | No | Provider request timeout in seconds (positive, capped at the total budget) |
| `LLM_TOTAL_TIMEOUT` | `60` | No | Max seconds for the entire fallback loop |
| `LLM_STREAMING` | `true` | No | Enable upstream token streaming. When false, the stream route emits the complete graph answer once |
| `SESSION_NAMING_ENABLED` | `true` | No | Auto-generate a session title from the user's first message using an LLM background task |

---

## Long-term memory

| Variable | Default | Description |
| --- | --- | --- |
| `MEMORY_ENGINE_URL` | *(empty)* | Base URL of the ChronaMind engine host, e.g. `http://127.0.0.1:8100`. Empty means no long-term memory |
| `MEMORY_ENGINE_TOKEN` | *(empty)* | **Secret.** The agent's delegating token on the engine host (Tier B) |
| `MEMORY_ENGINE_USER_TOKEN` | *(empty)* | **Secret.** The memory inspector's delegating token (Tier C), used only by `/api/v1/memory/*`. Empty disables those routes (503); the agent is unaffected. Never give it to the agent path |
| `LONG_TERM_MEMORY_COLLECTION_NAME` | `longterm_memory` | pgvector collection name |
| `MEMORY_SLOT_CLASSIFIER` | `llm` | `llm` recognises single-valued facts with a language model; anything else disables it |
| `MEMORY_SLOT_CLASSIFIER_MODEL` | *(empty)* | The one model the classifier may use; empty means `DEFAULT_LLM_MODEL` |
| `MEMORY_SLOT_TEMPORAL_ROUTING` | `off` | Routes grounded hypothetical slot values through the engine's existing assertion gate |
| `MEMORY_SLOT_PREFERENCE_CAPTURE` | `off` | Opts into explicit speaker-wide feedback-format and caption-language defaults using the same single structured call |
| `MEMORY_SLOT_PREFERENCE_PROFILE` | `literal-v1` | With capture enabled, `literal-v1` selects the original checks. `literal-v2` selects separate preference and personal-attribute response shapes. An unknown profile disables preference capture |

Both engine tokens must also be registered on the engine host in `CME_HOST_TOKENS`, each with `"delegate": true` and its
tier (`B` for `MEMORY_ENGINE_TOKEN`, `C` for `MEMORY_ENGINE_USER_TOKEN`). See [Memory](memory.md#configuration).

---

## Database

| Variable | Default | Description |
| --- | --- | --- |
| `POSTGRES_HOST` | `localhost` | PostgreSQL host |
| `POSTGRES_PORT` | `5432` | PostgreSQL port |
| `POSTGRES_DB` | `food_order_db` | Database name |
| `POSTGRES_USER` | `postgres` | Database user |
| `POSTGRES_PASSWORD` | `postgres` | Database password |
| `POSTGRES_POOL_SIZE` | `20` | SQLAlchemy connection pool size |
| `POSTGRES_MAX_OVERFLOW` | `10` | Max overflow connections above pool size |

---

## Auth

| Variable | Default | Required | Description |
| --- | --- | --- | --- |
| `JWT_SECRET_KEY` | — | Yes | Secret used to sign JWT tokens — use a long random string in production |
| `JWT_ALGORITHM` | `HS256` | No | JWT signing algorithm |
| `JWT_ACCESS_TOKEN_EXPIRE_DAYS` | `30` | No | Token lifetime in days |

---

## Cache (Valkey/Redis — optional)

When `VALKEY_HOST` is set, the app uses Valkey/Redis for memory search caching and rate limiting. When absent, it falls back to an in-memory TTL cache (not shared across instances).

| Variable | Default | Description |
| --- | --- | --- |
| `VALKEY_HOST` | `` (disabled) | Valkey/Redis host — leave empty to use in-memory fallback |
| `VALKEY_PORT` | `6379` | Port |
| `VALKEY_DB` | `0` | Database index |
| `VALKEY_PASSWORD` | `` | Password (if required) |
| `VALKEY_MAX_CONNECTIONS` | `20` | Connection pool size |
| `CACHE_TTL_SECONDS` | `60` | TTL for cached memory search results |

---

## Observability (Langfuse)

| Variable | Default | Description |
| --- | --- | --- |
| `LANGFUSE_TRACING_ENABLED` | `true` | Set to `false` to disable tracing entirely |
| `LANGFUSE_PUBLIC_KEY` | — | Langfuse project public key |
| `LANGFUSE_SECRET_KEY` | — | Langfuse project secret key |
| `LANGFUSE_HOST` | `https://cloud.langfuse.com` | Langfuse host (self-hosted or cloud) |

---

## Rate limiting

| Variable | Default | Description |
| --- | --- | --- |
| `RATE_LIMIT_DEFAULT` | `200 per day, 50 per hour` | Fallback limit |
| `RATE_LIMIT_CHAT` | `30 per minute` | POST /chat |
| `RATE_LIMIT_CHAT_STREAM` | `20 per minute` | POST /chat/stream |
| `RATE_LIMIT_MESSAGES` | `50 per minute` | GET/DELETE /messages |
| `RATE_LIMIT_LOGIN` | `20 per minute` | POST /auth/login |
| `RATE_LIMIT_REGISTER` | `10 per hour` | POST /auth/register |
| `RATE_LIMIT_MEMORY` | `60 per minute` | Every `/api/v1/memory/*` route |

When Valkey is configured, rate limiting is shared across all app instances. Without it, limits are per-process.

---

## Profiling (debug only)

Only active when `DEBUG=true`. Profiles every request and saves a JSON report when the request exceeds the threshold.

| Variable | Default | Description |
| --- | --- | --- |
| `PROFILING_DIR` | `/tmp/fastapi_profiles` | Directory for profile JSON files |
| `PROFILING_THRESHOLD_SECONDS` | `2.0` | Minimum wall time to trigger saving a profile. Set to `0` to profile every request. |

---

## Logging

| Variable | Default (dev) | Default (prod) | Description |
| --- | --- | --- | --- |
| `LOG_LEVEL` | `DEBUG` | `WARNING` | Log level |
| `LOG_FORMAT` | `console` | `json` | `console` for coloured dev output, `json` for structured production logs |

# Checkpoint B: journeys J1 to J5 live

All eight live checks passed in one uninterrupted timed session from a wiped stack with Groq `openai/gpt-oss-120b`. Both `npm run check` and `make check` passed on the tested commit.

| Field | Value |
|---|---|
| Commit | `9eb910968a66121863a458a1b6f0a6cacc6cf7b9` |
| Operating system | Arch Linux (`Linux 7.3.6-arch1-1 x86_64`) |
| Runtime | API CPython 3.14.10, engine CPython 3.12.16, Node v26.13.1 |
| Provider | Groq `openai/gpt-oss-120b` for chat and semantic slot classification |
| Driver / recorder | `mzloe` / Gemini 4 Neon |
| Start | `2026-11-30 04:33:09.605 UTC+02:00` (immediately before `down.py --wipe`, `up.py`, and `seed.py`) |
| Stack ready | `2026-11-30 04:33:27.794 UTC+02:00` (18.2s for wipe, boot, migrations, and Layla seed) |
| End | `2026-11-30 04:41:50.871 UTC+02:00` (after closing `/about` capture) |
| Total duration | `08:41` (under the 10-minute limit) |

| Journey | Result | Evidence | Duration | Notes |
|---|---|---|---|---|
| Evidence page opens | PASS | [checkpoint-b/00-evidence.png](checkpoint-b/00-evidence.png) | 00:35 | `/about` loaded without signing in, showing `Engine up`, architecture overview, and SHOWCASE citations. |
| J1 remember and update | PASS | [checkpoint-b/j1.png](checkpoint-b/j1.png) | 02:15 | Registered fresh user `checkpointb.en@example.com`. Sent "I live in Berlin", "I moved to Paris last week", and "Where do I live?". Assistant answered Paris. Known facts showed exactly 1 fact (`I moved to Paris last week`); "Where do I live?" appeared only in Conversation record (`6` entries), confirming `#320`. |
| J2 why do you believe that | PASS | [checkpoint-b/j2.png](checkpoint-b/j2.png) | 00:24 | Opened the Paris fact (`v_90e1b68b5979419fb22265163567fa05`). Detail drawer showed `Facts / Asserted`, `claim · none`, and source provenance (`From your own message in a chat`). |
| J3 what did you believe before | PASS | [checkpoint-b/j3.png](checkpoint-b/j3.png) | 00:44 | Opened `/time` and jumped to the turn marker before the Paris move (`4:34:59 AM`). Believed then showed `I live in Berlin`; Believed now showed `I moved to Paris last week`; Changes showed `changed` from Berlin to Paris. |
| J4 forget me (counts, three checks, new session) | PASS | [checkpoint-b/j4.png](checkpoint-b/j4.png) · [new session](checkpoint-b/j4-new-session.png) | 01:11 | Typed `DELETE` and erased memory. Receipt showed `deleted_versions: 9`, `deletion_epoch: 1`, `cleared_chat_sessions: 1`, `failed_chat_sessions: 0`, and all after-erasure checks passed. Opened a fresh chat session via "Ask the assistant again" and asked "Where do I live?"; assistant replied it had no information about where the user lives and Known facts showed `0`. |
| J5 Layla confirms the conflict | PASS | [checkpoint-b/j5.png](checkpoint-b/j5.png) | 01:25 | Signed in as `layla.demo@example.com` and opened the direct pending-claim link printed by `seed.py` (`/memory/v_fa90b8ecf7764643be7fed56ee866456`, per owner guidance because the engine's Conflicts list returns `0`). Confirmed the held claim `I might switch to a vegetarian diet`; it became `Asserted` and moved into Known facts (`Known facts (4)`). |
| Arabic pair | PASS | [checkpoint-b/arabic.png](checkpoint-b/arabic.png) | 01:32 | Signed out and registered fresh user `checkpointb.ar@example.com`. Sent `أنا ساكن في برلين` then `انتقلت إلى باريس`. Known facts showed exactly 1 fact (`انتقلت إلى باريس`), superseding `برلين`, with all 4 turns recorded in Conversation record. |
| Evidence page closes the run | PASS | [checkpoint-b/07-evidence-close.png](checkpoint-b/07-evidence-close.png) | 00:18 | Returned to `/about` to close the uninterrupted session. |

Owner decision: `@Abdulrahman-Ayman-Farid` assigned `@mzloe` as runner for Checkpoint B even though `@mzloe` built the bundle 5 screens (J3 Time Travel, J4 Forget, and the Evidence page), as was done for Checkpoint A ([issue #298 decision](https://github.com/eMinders/ChronaMind/issues/298#issuecomment-7263860604)).

Linked bugs: none

## J4 erasure receipt and after-checks

| Metric | Value |
|---|---|
| Request ID | `1e11a738-7d3b-4ca9-baf8-d212fd5eea4f` |
| Deleted versions | `9` |
| Deletion epoch | `1` |
| Dependents | `0` |
| Retired dependents | `0` |
| Rederived dependents | `0` |
| Deleted turns | `0` |
| Deleted entities | `0` |
| Deleted mentions | `0` |
| Cleared chat sessions | `1` |
| Failed chat sessions | `0` |
| Memory list is empty | `true` (Passed) |
| Export finds 0 items | `0` (Passed) |
| An item that existed before is now not found | `true` (Passed) |
| Chat history cleared | `true` (Passed) |

## Reproduction

Launch the disposable stack from the repository root with a Groq API key in the process environment and these four settings:

```dotenv
DEFAULT_PROVIDER=groq
DEFAULT_LLM_MODEL=openai/gpt-oss-120b
MEMORY_SLOT_CLASSIFIER=llm
MEMORY_SLOT_CLASSIFIER_MODEL=openai/gpt-oss-120b
```

Commands run on `9eb910968a66121863a458a1b6f0a6cacc6cf7b9`:

```bash
uv run --project apps/api python tools/demo/down.py --wipe \
  && uv run --project apps/api python tools/demo/up.py \
  && uv run --project apps/api python tools/demo/seed.py
cd apps/studio && npm run dev -- --host 127.0.0.1 --strictPort
```

Verification gates on the same commit:

```text
cd apps/studio && npm run check
tsc -b --noEmit passed
eslint . passed
prettier --check . passed
Test Files  18 passed (18)
Tests       156 passed (156)

make check
ruff check . passed
74 files already formatted
pyright: 0 errors, 0 warnings, 0 informations
207 passed, 19 skipped, 34 warnings
All checks passed
```

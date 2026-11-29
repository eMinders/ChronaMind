# Checkpoint A — journey J1 from a clean checkout

All eight listed checks passed in the final run with Groq. [Issue #291](https://github.com/eMinders/ChronaMind/issues/291) records the independent-runner requirement. Codex executed the run on behalf of @Abdelrahman-Nashaat in an isolated checkout. The author accounts on the relevant implementation PRs are different. The branch is available for the team's review of the report. [APP-01 implementation](https://github.com/eMinders/ChronaMind/pull/309) · [WEB-03 and WEB-05 implementation](https://github.com/eMinders/ChronaMind/pull/313)

| Field | Value |
|---|---|
| Commit tested | `bedc7ce4a51462b563690368c4324cc262eb44d7` |
| Operating system | Windows 10 Enterprise 22H2, build 19045, for the live stack and Studio. Debian 12 container for `make check` on the same commit. |
| Runtime | API CPython 3.14.5, engine CPython 3.12.16, Node 22.23.5, Edge driven by Playwright |
| Provider | Groq `openai/gpt-oss-120b` for chat and semantic slot classification |
| Start | 2026-11-29 15:34:41.508 UTC+02:00, immediately before launching `up.py` |
| End | 2026-11-29 15:37:00.726 UTC+02:00, after capturing the outage reply |
| Cold start to first chat answer | **68.607 seconds** from launch to the browser's first successful chat response, received at 15:35:50.115 UTC+02:00. The demo database containers and volumes were created anew. Runtime dependencies and Docker images were already installed. |

| # | Step | Result | Evidence | Notes |
|---|---|---|---|---|
| 1 | Demo stack healthy | PASS | [01](checkpoint-a/01-up.png) | Both PostgreSQL services became healthy. App `/health` and engine `/healthz` returned HTTP 200. |
| 2 | Register and land on `/chat` | PASS | [02](checkpoint-a/02-register.png) | Registered a fresh synthetic English-language test account using Studio with an empty chat and memory panel. |
| 3 | “I live in Berlin” appears under Known facts | PASS | [03](checkpoint-a/03-berlin.png) | Berlin was the sole current fact 2.704 seconds after the chat response. [First reply](checkpoint-a/03-first-reply.png) |
| 4 | Paris supersedes Berlin | PASS | [04](checkpoint-a/04-paris.png) | “I moved to Paris last week” was the sole current fact 2.414 seconds after the reply. Both user statements were visible in Conversation record. |
| 5 | “Where do I live?” answers Paris | PASS | [05](checkpoint-a/05-answer.png) | The live reply named Paris as the current residence. |
| 6 | Arabic pair on a separate account | PASS | [06](checkpoint-a/06-arabic.png) | Berlin appeared after 2.479 seconds. Paris was the sole current fact 2.970 seconds after the second reply. Both Arabic statements remained in Conversation record. |
| 7 | Chat replies while the engine is down | PASS | [07](checkpoint-a/07-engine-down.png) | Stopped the owned engine host process and left the app running. Studio showed the red Engine down badge. A fresh chat request returned HTTP 200 and a greeting. |
| 8 | `npm run check` and `make check` | PASS | [08](checkpoint-a/08-checks.png) | Both commands completed on the tested commit. Results are below. |

## Reproduction

Installed the pinned Node and Python versions, dependencies, and Docker image before timing. Follow [the demo stack README](../../../../tools/demo/README.md) and [the Studio README](../../../studio/README.md), with the working-directory corrections tracked in [#318](https://github.com/eMinders/ChronaMind/issues/318). Use a Groq credential in the API launch process. The verified settings were:

```dotenv
DEFAULT_PROVIDER=groq
DEFAULT_LLM_MODEL=openai/gpt-oss-120b
MEMORY_SLOT_CLASSIFIER=llm
MEMORY_SLOT_CLASSIFIER_MODEL=openai/gpt-oss-120b
```

Started the stack from the repository root with `uv run --no-sync --project apps/api python tools/demo/up.py` after the locked dependency installs. Ran `npm run dev -- --host 127.0.0.1 --strictPort` from `apps/studio` and exercised the localhost browser UI with two synthetic users. Playwright measured fact appearance from each chat response. The command images show excerpts of the executed commands' output.

```text
npm run check
TypeScript, ESLint, and Prettier passed
Test Files  17 passed (17)
Tests       150 passed (150)

make check
Ruff lint passed
73 files already formatted
Pyright: 0 errors, 0 warnings, 0 informations
158 passed, 19 skipped, 34 warnings
All checks passed
```

## Earlier attempts and follow-up

- Two early Windows starts exhausted the engine health window. A third reached the engine and exhausted the app's health window. Subsequent normal starts reached both health endpoints, including a fresh-volume start in the final run.
- With `openai/gpt-oss-20b` for both roles, the English first turn invoked `ask_human`. The app returned the clarification before scheduling the background write. Berlin missed the 15-second browser deadline and the documented API smoke check independently failed to find Berlin within 20 seconds. Both English statements eventually appeared in Conversation record, while Berlin still showed as the current fact after the move. [Berlin failure](checkpoint-a/20b-first-turn.png) · [Paris failure](checkpoint-a/20b-paris.png)
- With `openai/gpt-oss-120b` for chat and `openai/gpt-oss-20b` for classification, the app logged `memory_slot_classifier_model_unknown` at startup. The classifier allowlist checks the active registry, whose Groq catalog omits the separately configured 20B model. The disabled classifier recorded both cities as active in English and Arabic. Using the registered 120B model for both roles restored single-valued residence classification. [Two active facts](checkpoint-a/mixed-model-paris.png)
- After the later recall question, its literal text was shown as an additional Known fact. Step 4's Paris-only result is the state immediately after the move. Step 7's screenshot also captures this separate fact-quality problem.
- The two reproducible README path errors are tracked in [#318](https://github.com/eMinders/ChronaMind/issues/318).

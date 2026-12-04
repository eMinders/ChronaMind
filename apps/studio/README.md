# ChronaMind Studio (`apps/studio/`)

Frontend scaffold for ChronaMind Studio — a Vite, React 19, TypeScript (strict), Tailwind CSS v4, and shadcn/ui web application that talks to the FastAPI backend through a same-origin proxy.

## Prerequisites

- **Node.js 22 LTS** (`22.22.2+` required by the pinned toolchain; major version pinned in `.nvmrc` and `package.json#engines`: `>=22 <23`).
- **Backend application** listening on `http://127.0.0.1:8000`:
  - Full demo stack once APP-01 (`#277`) is merged: `uv run --project apps/api python tools/demo/up.py`
  - App-only development server from the repository root (available now): `make dev` (`cd apps/api && uv run python run.py`)

## Install

```bash
cd apps/studio
npm ci
```

## Development and Preview

Start the Vite dev server on port `5173`:

```bash
cd apps/studio
npm run dev
```

Build and preview the production bundle on port `4173`:

```bash
cd apps/studio
npm run build
npm run preview
```

Both `npm run dev` and `npm run preview` proxy `/api` and `/health` to `http://127.0.0.1:8000` (`changeOrigin: false`), so the browser uses a single origin and no CORS configuration is needed. With the backend running, `fetch("/health")` from the page returns HTTP 200.

## API types and client

The web app never hand-writes an API type. `src/api/schema.d.ts` is generated from the app's OpenAPI document
(`apps/api/docs/api/openapi.json`, itself exported by `apps/api/scripts/export_openapi.py`):

```bash
cd apps/studio
npm run gen:api
```

Run it whenever the backend's routes or response models change, and commit the result. `src/api/types.ts` only gives
the generated shapes short names.

Only `src/api/` talks to the server (an ESLint rule rejects `fetch` anywhere else). Use its typed functions:

| File        | Routes                                                                 | Token                   |
| ----------- | ---------------------------------------------------------------------- | ----------------------- |
| `auth.ts`   | register (JSON), login (**form** fields), create chat session          | none / user             |
| `chat.ts`   | chat history and send (only the new message; the server keeps history) | **session**             |
| `memory.ts` | the memory inspector (`apps/api/docs/memory.md`)                       | **user** (health: none) |

`client.ts` sends the right token per call and turns every error into an `ApiError` with a `code`. It handles all
three error shapes the server uses. `errors.ts` (`messageFor`) turns any error into one plain sentence. A 401 on a
signed-in call ends the session; a 401 from the login form ("Incorrect email or password") is a form error.

## Signing in and the chat page

- **Sign in** (`/login`): Register or Sign in, then the app opens a chat session at once. The session (user token +
  chat-session token) lives in `src/auth/sessionStore.ts`, outside React, with a `sessionStorage` copy, so a reload
  stays signed in and the client has the right token from the very first request. A 401 on a signed-in call ends the
  session and the login page says "Session expired"; a wrong password is only a form error.
- **Keep the tokens in `sessionStorage`, never `localStorage`.** They are tab-scoped on purpose: the user token
  can read and erase this user's memory through `/api/v1/memory/*`, so it must not outlive the tab or be shared
  between tabs.
- **Protected pages** (`RequireAuth`): chat, memory, time travel and forget. Login, Evidence and the start page are
  public. Tests that prepare `sessionStorage` call `sessionStore.reload()` to simulate a page load.
- **Chat** (`/chat`): the conversation on the left, the memory panel on the right. A send carries only the new message.
  After each reply the panel refreshes every 1.5 s until the memory has changed and held still for two refreshes, or
  for at most 15 s (`src/features/chat/memoryPolling.ts`), because the app writes memory a few seconds _after_ it
  answers. The send time of each message is kept for Time Travel (`turnMarkers.ts`).

Chat streams replies by default. To wait for the complete reply, set `VITE_CHAT_STREAMING=false` when starting Studio. In `apps/studio`, run `VITE_CHAT_STREAMING=false npm run dev`, or add `VITE_CHAT_STREAMING=false` to `.env.local` and restart Vite. For a production or mock bundle, set the variable before `npm run build` or `npm run build:mock` and rebuild. This mode posts the new message to `/api/v1/chatbot/chat`, shows the pending indicator, and replaces the displayed conversation with the server’s full history. The request allows 90 seconds. After a failure, the draft stays in the composer and Retry sends it again only when clicked.

## Memory Explorer

Open **Memory** to browse five categories and search the signed-in user's memory. The Chat memory panel and Explorer share the current list. The Explorer limits that list to 500 results and sends search terms of 2–300 characters to the memory API.

Open a row to inspect its lifecycle and provenance. Escape closes the drawer and returns focus to its opener. The drawer can also open from a signed-in link. Layla's seed command prints the link to her held claim. For contested claims, Confirm makes the claim a known fact and Deny retires it. After an uncertain response, the drawer reads the current item before allowing another decision.

## The demo spec, mock mode and failure drills

### End-to-end demo spec (`e2e/demo.spec.ts`, WEB-12)

One serial browser story plays the demo script, journeys J1–J5. No assertion reads the assistant's answer text.

| Journey | What it asserts                                                                                                                                                                              |
| ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| J1      | after "I live in Berlin" and "I moved to Paris last week", Known facts holds exactly one Paris fact and no Berlin fact (polled for up to 20 s), and Conversation record holds both sentences |
| J2      | the Paris fact's drawer says "asserted" and "From your own message"                                                                                                                          |
| J3      | at the Paris marker, "Believed then" holds Berlin and "Believed now" holds Paris                                                                                                             |
| J4      | after Forget, every after-erasure check is passed, and a new session's panel stays empty for 15 s after "Where do I live?"                                                                   |
| J5      | Layla confirms her held claim, and it is then under Known facts                                                                                                                              |

```bash
# live: the stack, the seed and Studio must be running (the global setup re-runs reset.py and seed.py)
uv run --project apps/api python tools/demo/up.py
uv run --project apps/api python tools/demo/seed.py
(cd apps/studio && npm run dev)           # in another terminal
(cd apps/studio && npx playwright install chromium && npm run e2e:live)

# mock: no backend and no LLM (what CI runs)
(cd apps/studio && npm run build:mock && npm run e2e:mock)
```

Layla's password is `DEMO_SEED_PASSWORD` if set, otherwise the one `seed.py` saved under `tools/demo/.state/`. On a
failure, the trace, screenshot and video are kept in `test-results/` (`npx playwright show-trace <trace.zip>`).

### Mock mode (`VITE_DEMO_MODE=mock`, WEB-13)

The on-stage fallback: fixture API responses for J1–J5, replayed by a mock service worker
(`src/mocks/handlers.ts`) as a small state machine. The badge binds to `src/mocks/fixtures/manifest.json` and shows
`DEMO DATA — synthesized fixtures` for schema-derived placeholders, `DEMO DATA — recorded with local model stub` for
controlled local recordings, or `DEMO DATA — recorded rehearsal` for recordings with an unspecified model source. Any email and
password sign in; `layla.demo@example.com` is Layla.

```bash
npm run build:mock && npx serve -s dist-mock     # the fallback bundle, served on its own
npm run record-fixtures                         # re-record src/mocks/fixtures/ from the live stack
```

`record-fixtures` needs Node 22.18 or later (it runs TypeScript through Node's built-in type stripping) and the live
stack with a working LLM key; it re-seeds Layla and leaves her claim confirmed, so run
`reset.py` and `seed.py` again before a live demo. It scrubs tokens, emails and chat-session references, and
`src/mocks/fixtures.test.ts` fails if any slips through. Each fixture is checked against its generated API type, so a
schema change that is not re-recorded fails `npm run check`. `src/mocks/fixtures/manifest.json` says whether the fixtures were recorded (`"source": "recorded"`, with
`recorded_at` per step) or are synthesized placeholders (`"source": "synthesized"`). Recorded fixtures may also name
`"model_source": "local_stub"`. The live build does not import the mock module or fixture files. A shared `/health` availability query polls once for the whole app, including Login and static routes. It shows an application outage separately from the engine indicator and refreshes engine health after recovery.

### Failure drills (WEB-14)

Run on the live stack (`tools/demo/up.py`, then `tools/demo/seed.py`, then `npm run dev`). Cause each failure, record
PASS or FAIL with a screenshot, and open a linked fix issue for every FAIL.

| #   | Cause                                                   | Expected                                                                                                                                                                         | Result                                                                                                                          |
| --- | ------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| D1  | Stop the engine host process                            | Chat replies; the panel and the Explorer show "The memory engine is unavailable" with Retry; the indicator reads "Engine down"; after a restart, Retry recovers without a reload | PASS, isolated disposable stack. [Engine outage capture](../api/docs/demo/evidence/missing/D1-engine-down.png)                  |
| D2  | Stop the app process                                    | Every page shows the network message, no blank page; recovers after a restart without a reload                                                                                   | PASS, isolated disposable stack, Login and all five static routes, screenshots in `apps/api/docs/demo/evidence/d2/`, 2026-12-01 |
| D3  | Edit `chronamind.auth` in sessionStorage to a bad token | The next request opens /login with "Session expired"                                                                                                                             | PASS, isolated disposable stack, 2026-12-01                                                                                     |
| D4  | Restart the app with an invalid LLM key                 | Chat shows its error inline after the app's timeout; memory pages work for the seeded user                                                                                       | PASS with deterministic loopback model refusal, isolated stack, 2026-12-01                                                      |
| D5  | Restart the app with `MEMORY_ENGINE_USER_TOKEN` empty   | Memory pages show "Memory inspector not configured"; chat works                                                                                                                  | PASS, isolated disposable stack, 2026-12-01                                                                                     |
| D6  | Pause the engine host for 12 s                          | "The memory engine is slow to answer" after 10 s; clears when the host resumes                                                                                                   | PASS, isolated disposable stack, notice at 10.5 s, 2026-12-01                                                                   |
| D7  | Double-click Forget and Confirm                         | One request each (network tab)                                                                                                                                                   | PASS, isolated disposable stack. J4 and J5 also count one POST per double-click in the browser spec.                            |

The mock suite passed locally with all five journeys green, including the provenance-bound badge assertion. A controlled
isolated stack also recorded 15 scrubbed responses using a deterministic loopback model endpoint and passed the real-app
journeys. The isolated evidence used temporary Docker Compose project `chronamind-drill-5d3-scabnx`, loopback ports
38441–38445, and state under `/tmp/studio-drill-5d3-scabNX`. D2 used a separate temporary project and ports 38541–38545.
Neither drill read or modified the existing demo state. D4 proves application handling with a controlled stub and does not
satisfy designated live-LLM credential acceptance. The D2 screenshots are sanitized local evidence and include signed-in
route-state assertions before outage, during outage, and after recovery. The earlier duplicate screenshots were removed.
The missing-drill captures are retained in `apps/api/docs/demo/evidence/missing/`. D1, D3, D5, D6, and D7 were captured
against isolated real stacks. D4 has a retained prior controlled-stub failure and memory-page capture. A clean rerun of D4
returned a normal deterministic response because that scratch endpoint was not configured to refuse requests, so the rerun
is excluded from the D4 failure claim. Neither result substitutes for designated live-laptop evidence.

#### Live-stack rerun with a real LLM (2026-12-02)

The same drills on the demo stack itself (`tools/demo/up.py`, wiped first), with Groq `openai/gpt-oss-120b`, on Windows 11
at `9bbaefe`, driven by Playwright. Screenshots are in `apps/api/docs/demo/evidence/live/`. D5 was not rerun here: it
needs the app restarted with `MEMORY_ENGINE_USER_TOKEN` empty, which the demo stack sets from its generated secrets file.
The isolated-stack result above stands for it.

| #   | Result | What was observed                                                                                                                                                                                                                                                                                                                                                      | Evidence                                                                                                                                                                                               |
| --- | ------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| D1  | PASS   | Engine host stopped: chat still replied; the panel and the Explorer showed "The memory engine is unavailable" with Retry; the indicator read "Engine down". After `up.py`, Retry recovered the Explorer and the indicator read "Engine up", with no reload                                                                                                             | [chat](../api/docs/demo/evidence/live/d1-chat-engine-down.png) · [Explorer](../api/docs/demo/evidence/live/d1-explorer-engine-down.png) · [recovered](../api/docs/demo/evidence/live/d1-recovered.png) |
| D2  | PASS   | App stopped: Memory, Time Travel, Forget and Chat each showed "Application unavailable · Can't reach the server" with Retry, never a blank page; recovered after `up.py` with no reload. Note: under the banner, a page's own error reads "Something went wrong (HTTP 502)" (the Vite proxy's answer)                                                                  | [Memory](../api/docs/demo/evidence/live/d2-memory.png) · [Chat](../api/docs/demo/evidence/live/d2-chat.png) · [recovered](../api/docs/demo/evidence/live/d2-recovered.png)                             |
| D3  | PASS   | Both tokens in `chronamind.auth` corrupted: the next request landed on /login with "Session expired"                                                                                                                                                                                                                                                                   | [login](../api/docs/demo/evidence/live/d3-session-expired.png)                                                                                                                                         |
| D4  | PASS   | App restarted with every provider key invalid: chat showed its error inline after the 60 s budget, with Retry; Layla's memory pages worked. With only the default provider's key invalid, chat falls back to another configured provider and keeps answering. Note: the inline text is the server's raw detail ("failed to get llm response after trying all models…") | [chat](../api/docs/demo/evidence/live/d4-chat-error.png) · [Layla](../api/docs/demo/evidence/live/d4-layla-memory.png)                                                                                 |
| D6  | PASS   | Engine host suspended for 12 s: no notice before 10 s; "The memory engine is slow to answer." at about 10.3 s; cleared after the host resumed                                                                                                                                                                                                                          | [notice](../api/docs/demo/evidence/live/d6-slow-notice.png) · [resumed](../api/docs/demo/evidence/live/d6-resumed.png)                                                                                 |
| D7  | PASS   | A double-click on "Erase all memory" sent one `POST /memory/forget`; a double-click on "Confirm claim" sent one `POST /memory/{id}/adjudicate`                                                                                                                                                                                                                         | [Forget](../api/docs/demo/evidence/live/d7-forget.png) · [Confirm](../api/docs/demo/evidence/live/d7-confirm.png)                                                                                      |

## Quality Gates

Run every gate in order (`tsc -b --noEmit`, `eslint .`, `prettier --check .`, `vitest run`):

```bash
cd apps/studio
npm run check
```

Individual commands:

- `npm run typecheck` — TypeScript project build check (`tsc -b --noEmit`)
- `npm run lint` — ESLint across the workspace (`eslint .`)
- `npm run format:check` / `npm run format` — Prettier formatting check / write
- `npm run test` — Vitest unit tests (`vitest run`)

## Directory Layout

Scaffolded directories (initially empty `.gitkeep` placeholders populated by follow-up tickets):

- `src/api/` — generated OpenAPI types (`schema.d.ts`), the typed client and one module per route group (see above)
- `src/auth/` — Reserved for authentication context and route guards (WEB-03)
- `src/components/` — Reserved for shared UI components and shadcn/ui primitives (WEB-04)
- `src/features/` — Reserved for feature modules
- `src/pages/` — Reserved for top-level route views
- `src/content/` — Reserved for static copy and evidence content
- `src/mocks/` — Reserved for mock data and handlers for recorded demo mode

Active scaffold directories:

- `src/lib/` — Shared helpers (`cn` class-name utility for shadcn/ui)
- `src/test/` — Vitest setup

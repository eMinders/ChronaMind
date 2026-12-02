# Demo readiness (APP-10)

The demo-laptop checklist, ticked **on the laptop itself**, and the record of two timed rehearsals. It will close the
Epic's demo-length and fallback metrics (#276) once the pending rows below are filled in. Local verification is recorded
where it was possible; demo-laptop-only checks remain pending until they are performed on that machine.

**Demo-laptop acceptance is pending.** Before the team run, the owners must agree on the laptop, presenter, attendees and private recording location. Record the date, commit and operator with the checklist. [APP-10 handover](https://github.com/eMinders/ChronaMind/issues/303)

> Note, not a tick: on 2026-12-01 a local checkout (Codex) passed `uv sync`, `npm ci`, `npm run check`,
> `npm run build:mock` and `npm run e2e:mock`, and served `dist-mock`; the local stack came up healthy, and its chat
> check was blocked by a placeholder LLM key. The same day the reviewer reported three consecutive green
> `npm run e2e:live` runs on a wiped Windows stack with Groq. On 2026-12-02 the reviewer ran `npm run e2e:live` on the
> merged Studio code (`9bbaefe`), on a wiped Windows stack with Groq, and it passed 5/5. The same run recorded the
> real-LLM fixtures and the D1–D4, D6 and D7 drill evidence (#355). All of this is context for the demo-laptop checks,
> not a substitute for them.

## Laptop checklist

| Item                                                                                             | Checked on | By  |
| ------------------------------------------------------------------------------------------------ | ---------- | --- |
| Docker images pulled; `uv sync` done for root and engine; `npm ci` done in `apps/studio`         | pending    |     |
| `tools/demo/up.py` cold start under 3 min; `tools/demo/check.py` PASS; `tools/demo/seed.py` done | pending    |     |
| `npm run e2e:live` green on the demo day                                                         | pending    |     |
| Mock build served in a second tab (`npm run build:mock && npx serve -s dist-mock`)               | pending    |     |
| LLM key valid and its quota checked in the provider account                                      | pending    |     |
| Browser zoom between 110 and 125 %, notifications off, other tabs closed                         | pending    |     |

## Rehearsals

Both rehearsals must be under 9 minutes. The switch to the mock build must take under 30 seconds.

In the mock build every chat reply reads "Recorded reply (demo data).". The badge identifies fixture provenance. The J4 question does not appear in
Conversation record. Rehearsal 1's forced switch should expect both.

| #   | Date    | Duration | Forced fallback                             | Switch time | Problems found           | Fixed in / accepted because |
| --- | ------- | -------- | ------------------------------------------- | ----------- | ------------------------ | --------------------------- |
| 1   | pending | pending  | Switch to the mock build mid-demo           | pending     | Not run on a demo laptop | pending                     |
| 2   | pending | pending  | LLM down: run J5 with the seeded Layla only | pending     | Not run on a demo laptop | pending                     |

Rehearsal 2 recording location is pending. Keep the recording outside Git.

The designated-provider D4 drill passed on the Groq demo stack on 2026-12-02. With all provider keys invalidated, chat showed an inline error after its 60-second budget and seeded Layla’s memory remained accessible. The Studio README records the earlier isolated runs and the later live results separately. [Chat screenshot](evidence/live/d4-chat-error.png) · [Layla screenshot](evidence/live/d4-layla-memory.png) · [Drill results](../../../studio/README.md#failure-drills-web-14) · [Owner’s evidence on #302](https://github.com/eMinders/ChronaMind/issues/302)

## How to run it

```bash
uv run --project apps/api python tools/demo/up.py && uv run --project apps/api python tools/demo/check.py
uv run --project apps/api python tools/demo/seed.py
(cd apps/studio && npm run dev)            # Studio on http://localhost:5173, in its own terminal
(cd apps/studio && npm run e2e:live)       # three green runs in a row before the demo
(cd apps/studio && npm run build:mock && npx serve -s dist-mock)   # the fallback, in a second tab
```

Every problem found during a rehearsal gets a linked fix issue or a written acceptance decision in the table above.

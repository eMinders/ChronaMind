# Demo readiness (APP-10)

The demo-laptop checklist, ticked **on the laptop itself**, and the record of two timed rehearsals. It will close the
Epic's demo-length and fallback metrics (#276) once the pending rows below are filled in. Local verification is recorded where it was possible; demo-laptop-only
checks remain pending until they are performed on that machine.

**Status: not yet run on the demo laptop.** The rows below are ticked only there.

> Note, not a tick: on 2026-12-01 a local checkout (Codex) passed `uv sync`, `npm ci`, `npm run check`,
> `npm run build:mock` and `npm run e2e:mock`, and the demo stack came up healthy; its chat check was blocked by a
> placeholder LLM key. The same day the reviewer ran `npm run e2e:live` three times in a row on a wiped stack (Windows,
> Groq): 3/3 green. Both are context for the demo-laptop checks, not a substitute for them.

## Laptop checklist

| Item                                                                                             | Checked on | By  |
| ------------------------------------------------------------------------------------------------ | ---------- | --- |
| Docker images pulled; `uv sync` done for root and engine; `npm ci` done in `apps/studio`         |            |     |
| `tools/demo/up.py` cold start under 3 min; `tools/demo/check.py` PASS; `tools/demo/seed.py` done |            |     |
| `npm run e2e:live` green on the demo day                                                         |            |     |
| Mock build served in a second tab (`npm run build:mock && npx serve -s dist-mock`)               |            |     |
| LLM key valid and its quota checked                                                              |            |     |
| Browser zoom between 110 and 125 %, notifications off, other tabs closed                         |            |     |

## Rehearsals

Both rehearsals must be under 9 minutes. The switch to the mock build must take under 30 seconds.

In the mock build every chat reply reads "Recorded reply (demo data).", and the J4 question does not appear in
Conversation record. Rehearsal 1's forced switch should expect both.

| #   | Date    | Duration | Forced fallback                             | Switch time | Problems found           | Fixed in / accepted because |
| --- | ------- | -------- | ------------------------------------------- | ----------- | ------------------------ | --------------------------- |
| 1   | pending | pending  | Switch to the mock build mid-demo           | pending     | Not run on a demo laptop | pending                     |
| 2   | pending | pending  | LLM down: run J5 with the seeded Layla only | pending     | Not run on a demo laptop | pending                     |

Recording of rehearsal 2 stored at: pending; no recording was created in this environment

## How to run it

```bash
uv run --project apps/api python tools/demo/up.py && uv run --project apps/api python tools/demo/check.py
uv run --project apps/api python tools/demo/seed.py
(cd apps/studio && npm run dev)            # Studio on http://localhost:5173, in its own terminal
(cd apps/studio && npm run e2e:live)       # three green runs in a row before the demo
(cd apps/studio && npm run build:mock && npx serve -s dist-mock)   # the fallback, in a second tab
```

Every problem found during a rehearsal gets a linked fix issue or a written acceptance decision in the table above.

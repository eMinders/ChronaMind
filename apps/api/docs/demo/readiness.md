# Demo readiness (APP-10)

The demo-laptop checklist, ticked **on the laptop itself**, and the record of two timed rehearsals. This closes the
Epic's demo-length and fallback metrics (#276). Every row below is filled in on the demo laptop; until then this file
is the checklist, not the result.

**Status: not yet run.** WEB-12 (`npm run e2e:live`), WEB-13 (`npm run build:mock`) and WEB-14 (the failure drills in
`apps/studio/README.md`) are in place; the laptop checks and rehearsals below have not been done.

## Laptop checklist

| Item | Checked on | By |
| ---- | ---------- | -- |
| Docker images pulled; `uv sync` done for root and engine; `npm ci` done in `apps/studio` | | |
| `tools/demo/up.py` cold start under 3 min; `tools/demo/check.py` PASS; `tools/demo/seed.py` done | | |
| `npm run e2e:live` green on the demo day | | |
| Mock build served in a second tab (`npm run build:mock && npx serve -s dist-mock`) | | |
| LLM key valid and its quota checked | | |
| Browser zoom between 110 and 125 %, notifications off, other tabs closed | | |

## Rehearsals

Both rehearsals must be under 9 minutes. The switch to the mock build must take under 30 seconds.

In the mock build every chat reply reads "Recorded reply (demo data).", and the J4 question does not appear in
Conversation record. Rehearsal 1's forced switch should expect both.

| # | Date | Duration | Forced fallback | Switch time | Problems found | Fixed in / accepted because |
| - | ---- | -------- | --------------- | ----------- | -------------- | --------------------------- |
| 1 | | | Switch to the mock build mid-demo | | | |
| 2 | | | LLM down: run J5 with the seeded Layla only | | | |

Recording of rehearsal 2 stored at: _(location; the recording itself is not committed)_

## How to run it

```bash
uv run --project apps/api python tools/demo/up.py && uv run --project apps/api python tools/demo/check.py
uv run --project apps/api python tools/demo/seed.py
(cd apps/studio && npm run dev)            # Studio on http://localhost:5173, in its own terminal
(cd apps/studio && npm run e2e:live)       # three green runs in a row before the demo
(cd apps/studio && npm run build:mock && npx serve -s dist-mock)   # the fallback, in a second tab
```

Every problem found during a rehearsal gets a linked fix issue or a written acceptance decision in the table above.

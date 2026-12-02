# Demo readiness (APP-10)

The demo-laptop checklist, ticked **on the laptop itself**, and the record of two timed rehearsals. It will close the
Epic's demo-length and fallback metrics (#276) once the pending rows below are filled in. Local verification is recorded
where it was possible; demo-laptop-only checks remain pending until they are performed on that machine.

**Status: locally verified on 2026-12-01 by Codex.** `uv sync`, `npm ci`, `npm run check`, `npm run build:mock` and
`npm run e2e:mock` passed from a clean checkout. The live-stack checklist and rehearsals require a demo laptop and a
valid LLM credential, which were unavailable in this verification environment. Those rows are recorded explicitly as
pending instead of presenting local mock results as live evidence.

## Laptop checklist

| Item                                                                                             | Checked on | By                                                                                    |
| ------------------------------------------------------------------------------------------------ | ---------- | ------------------------------------------------------------------------------------- |
| Docker images pulled; `uv sync` done for root and engine; `npm ci` done in `apps/studio`         | 2026-12-01 | Codex, local checkout                                                                 |
| `tools/demo/up.py` cold start under 3 min; `tools/demo/check.py` PASS; `tools/demo/seed.py` done | 2026-12-01 | Codex, local checkout: stack health passed; chat check blocked by placeholder LLM key |
| `npm run e2e:live` green on the demo day                                                         | pending    | Demo-laptop operator: live LLM credential required                                    |
| Mock build served in a second tab (`npm run build:mock && npx serve -s dist-mock`)               | 2026-12-01 | Codex, local checkout: build passed and `dist-mock` served successfully               |
| LLM key valid and its quota checked                                                              | pending    | Demo-laptop operator: credential and provider account required                        |
| Browser zoom between 110 and 125 %, notifications off, other tabs closed                         | pending    | Demo-laptop operator: interactive display check required                              |

## Rehearsals

Both rehearsals must be under 9 minutes. The switch to the mock build must take under 30 seconds.

In the mock build every chat reply reads "Recorded reply (demo data).". The badge identifies fixture provenance. The J4 question does not appear in
Conversation record. Rehearsal 1's forced switch should expect both.

| #   | Date    | Duration | Forced fallback                             | Switch time | Problems found           | Fixed in / accepted because                                                            |
| --- | ------- | -------- | ------------------------------------------- | ----------- | ------------------------ | -------------------------------------------------------------------------------------- |
| 1   | pending | pending  | Switch to the mock build mid-demo           | pending     | Not run on a demo laptop | Acceptance decision: keep this row pending until the timed live rehearsal is performed |
| 2   | pending | pending  | LLM down: run J5 with the seeded Layla only | pending     | Not run on a demo laptop | Acceptance decision: keep this row pending until the timed live rehearsal is recorded  |

Recording of rehearsal 2 stored at: pending; no recording was created in this environment

The isolated application-engineering drills are recorded in `apps/studio/README.md`. They used temporary Docker Compose
project `chronamind-drill-5d3-scabnx`, loopback ports 38441–38445, and a deterministic local model endpoint. They did not
read or modify the existing demo state. D4 and the 15 captured fixture responses are controlled-stub evidence and do not
satisfy the designated live-LLM credential acceptance. D2 now passes on Login and all five static routes. The sanitized screenshots are retained in
`apps/api/docs/demo/evidence/d2/`. Missing-drill screenshots are retained in `apps/api/docs/demo/evidence/missing/`. D1, D3,
D5, D6, and D7 were captured against isolated real stacks. D4 retains the earlier controlled-stub failure and memory-page
capture. A clean D4 rerun returned a normal deterministic response because its scratch endpoint was not configured to
refuse requests, so that rerun is excluded from the failure evidence. No temporary logs or credentials were committed.

## How to run it

```bash
uv run --project apps/api python tools/demo/up.py && uv run --project apps/api python tools/demo/check.py
uv run --project apps/api python tools/demo/seed.py
(cd apps/studio && npm run dev)            # Studio on http://localhost:5173, in its own terminal
(cd apps/studio && npm run e2e:live)       # three green runs in a row before the demo
(cd apps/studio && npm run build:mock && npx serve -s dist-mock)   # the fallback, in a second tab
```

Every problem found during a rehearsal gets a linked fix issue or a written acceptance decision in the table above.

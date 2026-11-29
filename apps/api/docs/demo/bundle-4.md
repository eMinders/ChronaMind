# Bundle 4 browser verification

The Studio build at `78110e8558f09648fe2fb3a257bda9f7596e1ee4` was exercised in Edge with Playwright against the local FastAPI app, memory engine host, and disposable PostgreSQL databases. The two live chat turns used Groq `openai/gpt-oss-120b` for chat and slot classification. The Layla seed and reset commands used synthetic data and needed no model calls.

| Ticket | Verified behavior | Evidence |
|---|---|---|
| #292 | J1 produced Paris as the sole current fact and the Chat and Explorer counts agreed. Search found the Paris claim. An unrelated term returned “No matches”. | [Paris search and item](bundle-4/paris-provenance.png) |
| #292 | Explorer showed an error with Retry after stopping the engine. The app stayed running. Retry restored the current facts after the engine restarted. | [Engine offline](bundle-4/explorer-outage.png), [Explorer recovered](bundle-4/explorer-recovered.png) |
| #293 | The Paris drawer showed its asserted lifecycle and readable chat source. An earlier conversation entry showed kind episode and lifecycle observed. Escape preserved the Explorer search. | [Paris source](bundle-4/paris-provenance.png), [conversation episode](bundle-4/episode.png) |
| #282, #292 | Layla signed in from the printed held-claim link and returned to that detail route. Three known facts were visible behind the drawer. The held claim was accessible by its ID while the engine list count for Conflicts remained zero. | [Held claim](bundle-4/held.png) |
| #294 | Confirm refreshed the same item as asserted, removed the action controls, and added exactly one matching known fact. A second signed-in user received the uniform missing response and saw no claim content. | [Confirmed claim](bundle-4/confirmed.png) |
| #282, #294 | Reset cleared both chat sessions, returned empty memory and an empty export, and made the old ID unreadable. The new seed produced a different held ID. Deny retired the new claim and the original statement remained as a conversation episode. | [Denied claim](bundle-4/denied.png) |

`npm run check` passed type checking, lint, formatting, and 155 tests. The targeted tests cover the 300 ms search debounce, focus and query preservation, opaque provenance and depth navigation, duplicate submit prevention, and authoritative refresh after 409 or uncertain 502 responses.

## Continuation verification

On a fresh local demo database, two seed runs returned the same held-claim ID, three known facts, and five conversation entries. Reset verified the old IDs, and reseeding produced a new held-claim ID with the same counts. A second consecutive reset reported zero deleted versions, empty memory, an empty export, and no recorded prior ID.

The Groq chat smoke test initially missed its 20-second deadline for Berlin when the graph paused for clarification. After updating the system prompt to acknowledge personal updates directly, restarting the app and running `tools/demo/check.py` with a new user passed. The engine returned Paris as the sole current fact after the move. The Studio suite passed all 155 tests, including the repeated-search debounce case, and `npm run build` produced the production bundle.

The separate [Checkpoint A report](checkpoint-a.md) documents the earlier baseline run, runner details, model settings, and prior failures. Team review of that evidence remains part of PR #317.

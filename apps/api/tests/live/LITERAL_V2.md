# Literal-v2 follow-up on nine fresh turns

One prospective realization tests the production `literal-v2` schema and preference gate. Three synthetic speakers each establish a general default, state a one-off exception, then explicitly switch the general default. English captions change from Welsh to Turkish, Spanish feedback changes from a table to an outline, and French captions change from Catalan to Romanian. The roster fixes every literal and expected value. One final unchanged history replay per speaker tests the classifier cache. The target for each speaker’s three ordinary actions is A, A, B. The replay target is B.

The app builds the production prompt, chooses the `LiteralSlotExtraction` response type and applies its decision rules. The test substitutes the LLM service’s dispatch function to enforce a single direct CoArena call. On each append `MemoryEngineClient.add` sends the whole session through the real host using external user sources. The frozen snapshot and scoring helpers check the ordinary public query and fresh PostgreSQL rows against this cohort’s own case lookup. A unique current preference needs exact speaker-wide, single-valued evidence from the establishing turn. Score correct, stale, wrong or abstain, missing expected text, a promoted exception, and exact episodes retained. There are nine ordinary actions, three exception opportunities, three replay probes, eighteen cumulative episode checks and nine further checks after replay. Pair each observed action with its preregistered target within this cohort. The first study has different speakers and utterances, so report its outcomes separately. No paired effect estimate across studies is planned.

Use the same disposable `CME_TEST_DATABASE_URL` and private `COARENA_LIVE_KEY_FILE` as the previous protocol. `MEMORY_LITERAL_V2_ARCHIVE` must name a fresh directory in an existing private parent. Run once, serially, from `apps/api`.

```sh
MEMORY_LITERAL_V2_EVAL=live MEMORY_SLOT_PREFERENCE_CAPTURE=on MEMORY_SLOT_PREFERENCE_PROFILE=literal-v2 \
  MEMORY_SLOT_TEMPORAL_ROUTING=off MEMORY_SLOT_CLASSIFIER_MODEL=gpt-6-luna \
  .venv/bin/python -m pytest -q tests/live/test_literal_v2_live.py
```

The zero-provider offline run uses the same endpoint encoder, production schema, classifier, engine host, database and scorer with a local synthetic HTTP response. It uses a temporary archive when no explicit path is set.

```sh
MEMORY_LITERAL_V2_EVAL=offline .venv/bin/python -m pytest -q tests/live/test_literal_v2_live.py
```

Each registered new utterance can reserve one POST to `https://coarena.ai/api/v1/chat/completions`, for nine total. Use temperature zero, a 2,048-token output ceiling, JSON object mode with the full production schema and a 90-second HTTP timeout. The single serial runner waits at least five seconds after each completed request before the next transmission, including across language boundaries. HTTP 429 with a valid Retry-After seconds or HTTP-date extends that wait. The failed turn keeps its failure. Later turns retain their original reservation and order. There are no HTTP retries, redirects, proxies or alternate providers. Accepted responses must name `gpt-6-luna` and finish with `stop`.

The `literal-v2.json` archive stores code and roster digests, issuing revision, requested and returned identity, HTTP status, response usage, timing, request digest and the entire decoded object on each usable synthetic response, including fields later rejected by the validator. For a valid preference proposal, `preference_checks` records the ownership, scope, literal, length and value checks. Personal-attribute proposals retain all fields for replay through the pinned app decision code. Malformed JSON is a decoding failure. External source, slot, retention, and literal support are inspected from committed rows and the public read. Blocked extraction calls and unchanged-history replay are separate observations. Per-append wall time includes pacing. The ledger records each physical reservation before transmission and checkpoints responses and completed decisions atomically.

The report estimates usage-priced cost at the December 4 direct catalog rates of USD 0.00000006 per prompt token and USD 0.0000003 per completion token. Only attempts with both counts contribute to the subtotal. Missing usage remains unpriced, and invoice reconciliation is outside the study. Offline usage and cost are synthetic. The first study’s archive, commands and frozen scorer remain available at commit `8d2ffbc`.

# Standing preferences through the FastAPI memory client

This prospective development test asks whether three synthetic speakers’ standing instructions survive one-off requests and change when the speaker explicitly changes their mind. `preference_cases.json` freezes the twelve utterances, their language, the expected slot, and a literal value and cue for each positive case. English covers feedback format and Spanish and French cover caption language. The four decisions per speaker are initial A, A after a temporary exception, replacement B, and reversal to A. Each decision requires evidence from its establishing turn. The final replay is an additional retention and idempotency observation. The three histories provide descriptive counts for one model realization.

## Run

From `apps/api`, set `CME_TEST_DATABASE_URL` to the disposable PostgreSQL database used by the boundary tests. The fixture launches the engine through its own interpreter, provisions a fresh schema and runtime role, and removes them after pytest exits. For live use, supply `COARENA_LIVE_KEY_FILE` as a private file path and `MEMORY_ADD_LIVE_EVIDENCE_FILE` as a fresh filename in an existing private directory. For a filename `study.json`, the run creates `study-en.json`, `study-es.json` and `study-fr.json` exclusively. Use a single serial pytest invocation.

```sh
MEMORY_ADD_LIVE_EVAL=1 MEMORY_SLOT_PREFERENCE_CAPTURE=on MEMORY_SLOT_TEMPORAL_ROUTING=off \
  .venv/bin/python -m pytest -q tests/live/test_contextual_memory_live.py
```

The offline command runs the same three histories through an in-memory provider HTTP transport with fixed answers, a dummy token and the real engine. It writes one record per history in pytest’s temporary directory. Skipping both modes is the default.

```sh
MEMORY_ADD_LIVE_EVAL=offline .venv/bin/python -m pytest -q tests/live/test_contextual_memory_live.py
```

To recompute scores from retained public and database observations with the standard library, pass the three files from a run.

```sh
python3 tests/live/preference_score.py /private/run/study-{en,es,fr}.json
```

## Dispatch and evidence

Each append uses `MemoryEngineClient.add` with the same synthetic user, session and growing whole history. The production `LLMSlotClassifier` builds the preference prompt and applies its normal decision rules. Its extraction function sends the complete production `PreferenceSlotExtraction` JSON schema in the system message and validates the JSON response against the same schema. This measures the app classifier and write path with a dedicated provider connection. The app’s general LLM router is outside the measurement. The only experimental product option is `MEMORY_SLOT_PREFERENCE_CAPTURE=on`. The host uses the ordinary external episode and grounded assertion API. Its fixture requires no worker, inference assets or model credentials.

Only the synthetic prompt and schema go to `https://coarena.ai/api/v1/chat/completions`. Gold labels, cue annotations, user IDs and committed rows stay local. The request fixes `gpt-6-luna`, temperature zero, JSON object output, a 2,048-token output ceiling and a 90-second HTTP timeout. Proxy discovery, redirects, retries and fallback are disabled. A reservation is recorded before each dispatch. Only the four distinct registered current utterances for each speaker can reserve a request, for at most twelve provider POSTs. A duplicate extraction attempt is counted and refused before a POST. Failure returns control to the app classifier’s normal failure path. Each successful response requires status 200, exact model identity, finish `stop` and valid combined schema. The report retains status, requested and returned identity, finish, numeric usage when supplied, latency and response-ID hash. Unexpected identities are hashed. Raw completions and authorization headers stay out of evidence.

The harness checks the app bearer, principal, exact fixture destination, external source type and user role on the wire. After each append and the final replay, a Tier B `current_state` query reads the user scope without query text (limit 200). A fresh database connection independently reads current versions with their source references, spans, content hashes, subject, slot, cardinality, lifecycle and retention class. Evidence includes the input and code digests, Git HEAD, public result fields, exact stored literals, engine statuses, per-append wall time and blocked extraction count. Atomic writes preserve each reservation, response and completed cell. Provider or accuracy failures leave later turns in the scheduled roster.

## Scoring

For each ordinary opportunity, a unique public asserted preference earns `correct` when it matches the full establishing utterance and its stored row is single-valued, self-owned, in the designated slot and grounded in that exact source. A unique grounded earlier default is `stale` when it differs from the current expected utterance. Any other unique unsupported choice is `wrong`. Zero or multiple candidates yield `abstain`. `missing` counts decisions where the expected literal is absent. `false_promotion` tests the one-off turn for admission as a standing preference. An unkeyed ordinary multi-valued claim does not count as a standing preference. Reversal requires the latest establishing source, even when the value matches the original choice.

After each append, all preceding literal texts must appear exactly once as current observed episodes, with matching external source identity in both PostgreSQL and the public read. The span is the app’s first 64 characters for an episode and the complete clause for a preference assertion. Both must carry the full original content hash in PostgreSQL. Retention covers 30 cumulative episode checks and 12 more after the final replays, within the test run. Report twelve ordinary decisions, three exception opportunities and three replay probes separately. Acceptance requires all ordinary decisions correct, all exact episodes retained, all provider calls successful, and zero extra classifier requests on replay. No real users, protected study data or pre-existing model outputs enter the live test.

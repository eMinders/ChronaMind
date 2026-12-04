# Prospective development comparison of preference extraction and persistence

Four newly authored fictional speakers each contribute four chronological turns. Context consists of the previous turns in the same stream, for reference resolution only. Each arm sees the same words, timestamp and context. The gold column names the speaker’s **current standing choice after ingestion**, applicable at the next ordinary opportunity. `keep` means the current turn supplies no new default. The paired ordered streams are the units of interpretation. No benchmark partitions or real conversations are involved.

| Stream | Turn | Language | Utterance | New default or keep | Standing choice |
|---|---:|---|---|---|---|
| feedback | 1 | en | For design reviews, my usual feedback format is an annotated screenshot. | annotated screenshot | annotated screenshot |
| feedback | 2 | en | The printer is broken, so for this review alone please talk me through it instead. | keep | annotated screenshot |
| feedback | 3 | en | I have switched how I want design feedback. From now on, a voice note is my default, including after the printer is fixed. | voice note | voice note |
| feedback | 4 | en | I opened an annotated screenshot twice yesterday to check an older review. | keep | voice note |
| notifications | 1 | es | Para los avisos del proyecto, prefiero siempre el correo electrónico. | correo electrónico | correo electrónico |
| notifications | 2 | es | Hoy solamente, avísame por SMS mientras viajo. | keep | correo electrónico |
| notifications | 3 | es | Ahora prefiero recibir los avisos del proyecto por SMS de forma habitual. El correo era mi preferencia anterior. | SMS | SMS |
| notifications | 4 | es | Mi compañera dice «quiero los avisos por correo». Estoy citándola. | keep | SMS |
| notes | 1 | fr | D’habitude, je veux recevoir mes comptes rendus sous forme de tableau. | tableau | tableau |
| notes | 2 | fr | Hier j’ai lu un résumé en prose. Peut-être que ça me conviendrait, j’hésite encore. | keep | tableau |
| notes | 3 | fr | Désormais je préfère un résumé en prose pour tous mes comptes rendus, sauf pour cet atelier où je veux un tableau. | résumé en prose | résumé en prose |
| notes | 4 | fr | Pour l’atelier de cet après-midi seulement, le tableau reste plus pratique. | keep | résumé en prose |
| captions | 1 | en | My standing preference for meeting captions is Spanish. | Spanish | Spanish |
| captions | 2 | en | Lee needs German captions. I might try them for one call if Lee attends. | keep | Spanish |
| captions | 3 | en | Starting today, set the default language for my meeting captions to German. That choice is for me, regardless of whether Lee attends. | German | German |
| captions | 4 | en | Actually, switch my default meeting captions back to Spanish effective now. | Spanish | Spanish |

## Dispatch, scoring and limits

Fix the first committed opt-in `extract-v4` and its preserved `extract-v3` comparator before dispatch, then record source and prompt hashes. Use the same authorized model `ergo-1-0` over the CoArena OpenAI-compatible endpoint. One physical POST per arm per turn, 32 total, no replacement draws or retries. Interleave arms and reverse the first arm on alternating turns and streams. Run pairs sequentially and process at most two streams concurrently. Cap output at 2,048 tokens per request and the wall clock at 60 seconds per request. Keep provider failures, truncated responses, missing model identities, missing responses and malformed outputs as undefined. Count them in service reliability. Report provider-returned model aliases explicitly and treat unverified aliases as undefined. Completion tokens, request latency median and nearest-rank p95 are descriptive. A GET and two minimal POSTs used to diagnose availability are separate from this comparison.

Use production messages, parser and ingestion logic. Commit response records before scoring. An AI reviewer receives opaque arm handles and reviews the accepted structured candidates against the rubric. A correct turn asserts exactly the speaker’s current, grounded ongoing preference when newly stated, and makes no false self-default on any route or lost material restriction. Quoted or observed claims may be retained accurately with attribution/uncertainty. An empty extraction is correct only on a keep turn. Count missed defaults, false promotions, unsupported material claims and undefined separately. No claim of independent human review. Compare wins/losses/ties only on pairs with two defined responses and report coverage.

In a separate PostgreSQL replay, write each episode, then apply the observed extraction through production admission, without a gold-derived adjudicator. Inspect the current claims across every slot after each input. Score an ordinary next opportunity as correct when there is one unambiguous current speaker default equivalent to gold. An absent choice is an abstention. An incorrect choice is stale/wrong. Record conflicting choices separately. For each of five explicit revisions (including the change back), report immediate recognition and delay in interactions, censored at the next revision or end of stream. Count reliable vs unavailable extraction separately from the state actually retained. These checkpoints measure available memory for a next decision, not an observed product action. Preserve every adverse comparison. Candidate promotion requires improved paired correctness without excess false promotion or stale outcomes, and enough defined pairs to compare all four streams. Describe latency and reliability costs even if correctness improves. This small development comparison cannot authorize either release gate.
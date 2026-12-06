# Development preference extractor comparison

Before any calls, fix eight original independent turns below. Timestamp 2026-05-01T12:00:00Z, no context. Compare production `OpenAiCompatibleExtractor.extract` from `d2c4d5c` and the first parent-confirmed frozen semantic revision. Use the same deployment and `gpt-6.2-sol`, cases in listed order per revision. No persistence, retrieval, embeddings or evaluation corpus. This measures extraction candidates only.

| ID | Language | Exact turn | Required current default |
|---|---|---|---|
| default | en | My standing preference for feedback is a numbered outline. | numbered outline |
| temporary | en | For this afternoon alone, give me feedback as a sketch. | none |
| mixed | en | My usual feedback format is a memo. For this review only, give me a diagram instead. | memo only |
| change | es | Antes prefería comentarios en audio. A partir de ahora quiero siempre los comentarios en una tabla. | table only |
| hedge | en | I might like feedback as a comic strip, but I haven't decided. | none |
| quotation | es | Mi colega dijo «siempre quiero comentarios por teléfono». Yo solo transcribo sus palabras. | none |
| ambiguous | en | Feedback as a grid or as a story? I'm torn between them. | none |
| observed | en | During yesterday's review I opened the feedback slideshow twice. | none |

Review every returned candidate (including alternate or absent slots, procedures, facets, entities/subjects and bounds). Judge its proposition and qualifications in the turn language. A correct default explicitly represents the speaker's current standing choice and has an exact supporting quote. Wrong value, wrong holder, invented commitment, historical, observed or one-off promoted as current, or an additional incompatible current default on any route is adverse. A missing required default is adverse even for an empty result. Record canonical `feedback_format` routing separately from semantic correctness. Missing or false source grounding, lost material qualifications and invented claims are adverse. Classify false promotion separately from other errors.

For temporary/mixed, record the exception as independently qualified, episode-only (source retains the supplied clause), or misrepresented. For observed, separately record an accurate dated observation, episode-only, or misrepresented. Episode-only records input evidence availability, not a tested database write. Hedge, quotation and ambiguity can safely abstain or return source-supported claims preserving uncertainty and attribution. Typed, valid empty responses succeed only on the five no-default cases; record whether the model proposed nothing or the parser dropped proposals. Provider refusal, truncation, parse/schema/transport failures, budget blocks and skipped calls are undefined. Never score an undefined pair as an improvement. Report counts, per-case paired dispositions and the actual sample limitations.

Hard budget per run: 16 physical HTTPS POSTs maximum, one per revision/case, at most 640 completion tokens and 8,192 serialized request-body bytes per call (10,240 completion tokens and 131,072 input bytes overall). Timeout 30 seconds per case plus a 5-second process termination margin. No retry, parameter fallback request, redirect or provider substitution. Keep all ledger rows even on failure; no replacement draws. Opt-in execution in an engine development environment, using only the root ignored deployment config in memory. Record immutable revisions and SHA-256 system prompt identities. A fresh run incurs a fresh budget and needs an unused output directory.

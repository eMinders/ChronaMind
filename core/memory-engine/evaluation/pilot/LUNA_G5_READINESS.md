# Direct Luna embedding and billing readiness for G5

This is a pre-enrollment capability check on the direct CoArena endpoint. The December 4 model catalog listed `gpt-6-luna` and had no model identifier containing `embed`. The earlier `/embeddings` check used Ergo. The capability of the direct Luna profile has not been tested here.

Use one authenticated POST to `https://coarena.ai/api/v1/embeddings` with the exact model `gpt-6-luna` and a single authored string, `The notebook is on the shelf.`. Allow 20 seconds. Do not retry, substitute another model, or send any gate data. Record the HTTP status, exact-model match, receipt-header availability, validated finite vector dimensionality and reported token usage when present. A rejection diagnoses this request only. Record the catalog tariff fields separately from independently invoiced amounts. This is separate from the 45-call limit for the paired language study and consumes no study turn. No custody edition is opened.

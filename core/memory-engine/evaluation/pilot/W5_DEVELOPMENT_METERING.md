# Development provider metering

For an independently eligible development campaign, pin the provider model revision, tariff, retention policy and rate limit before dispatch. Assign a sink to each cluster, noise condition, arm and operation. Wrap the semantic call with `observe_provider_attempts(sink)` from `w5_dev_meter`. Both integrated chat protocols notify the observer at the physical POST boundary. A parameter retry can produce two receipts for one semantic call. Record local work separately and include each scheduled unit in the export.

Persist every `AttemptUsage` supplied to the sink, including failed requests, and retain the job's dispatch log for crash reconciliation. The observer emits on completion. For each resolved response, `metered_attempt(usage, operation, extra_usd=...)` builds the attempt row. Supply the applicable additional charge in USD. A missing request ID or token count raises `unresolved_provider_attempt`. Reconcile ambiguous timeouts and interrupted jobs against independent provider records before preparing the summary. An HTTP success can precede a semantic parsing failure. Record semantic outcomes with the arm trace.

Have an independent reviewer normalize the complete run-scoped provider activity into the JSON contract from `python -m evaluation.pilot.w5_dev_feasibility --statement-schema`. Include separately identified failed and zero-charge attempts. Use the provider request ID and unrounded per-request billed USD. This contract supports a single flat token tariff with identifiable per-attempt extras. Providers offering only aggregate invoices or rounded charges need separate reconciliation before this tool can support them.

Bind the SHA-256 of the exact statement bytes in `provider_statement_sha256` in the approved development export. From the engine directory, run the following with the independently reviewed export digest and the two approved summaries.

```sh
python -m evaluation.pilot.w5_dev_feasibility --sha256 "$EXPORT_SHA256" \
  --provider-statement-fd 3 < "$DEV_EXPORT" 3< "$PROVIDER_STATEMENT"
```

The `budget.reconciliation` result records the statement digest, matched physical attempt count and observed billed USD. The tool checks token counts, per-attempt charges, the model and tariff revisions, and exact receipt coverage in both directions. Independent review establishes statement provenance, campaign completeness, arm attribution and input eligibility. The tool makes no provider requests.

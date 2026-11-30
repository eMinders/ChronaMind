# Pre-W5 J7 testing matrix

**J7 is unsigned.** This audit records technical evidence only. It uses synthetic fixtures and development suites. It confers no pilot, split-access, or confirmatory authorization.

Run identifiers resolve to commands, results, and limitations in the [evidence manifest](j7-evidence.md). Test filenames are relative to `tests/integration/` unless stated otherwise. Acceptance criteria come from [PROJECT_ROADMAP.md §G](../../PROJECT_ROADMAP.md#g-mandatory-testing--verification-matrix).

## Mandatory rows

| Row | Evidence and disposition |
|---|---|
| M-DOC | Mechanical hard checks passed. Advisory phrasing scan hits remain for reviewer disposition. |
| M-CP | Exact scenario-level CP bounds match the committed reference output. |
| M-SQL-RED | Reduced-schema bitemporal SQL completed 43/43 assertions. |
| TEMP-Q | Pure and PostgreSQL predicate tests cover current, historical as-of, change window, audit as-of, half-open boundaries, containment, future guards, archived visibility, and restricted-role execution. Passed. |
| T1–T5 | Archival precondition and deletion-closure tests passed. T1/T2 reject invalid archival, T3/T4 accept valid S/C branches, and T5 verifies replacement deletion closure. |
| INV-1 | Full-schema and lifecycle tests cover active provenance requirements. **Review gap remains** for a distinct archived-without-provenance rejection against the `retired/source_deleted` exception. |
| INV-2–6 | Full-schema constraints, update guards, overlap rejection, supersession retention, staging exclusion, and transaction cases passed. |
| INV-7-RLS | Forced RLS, restricted-role grants, cross-user access, tenant foreign keys, and deletion isolation passed. CI recorded 60 Suite I development probes with zero cross-user exposures and 20 scope rejections. |
| INV-8-DEL | Retrieval deletion, leak scanning, content-free audit, derived closure, re-derivation, retirement, rollback, and seven/eleven-channel development reports passed. P recorded 0/20 leaking scenarios. A8 remains the positive control. |
| INV-9-IDEM | Replay, SKIP LOCKED, same-user serialization, commit-conflict retry, durable duplicate keys, and the new eight-worker slow-lane test passed. |
| CLK-REP | Replay sorting, exact 1 µs ties, persisted watermarks, historical target guards, and audit-belief clock guards passed. |
| LOAD-CONC | The new mandatory test uses eight independent connections, four workers per user across two users, same-user contention, `claim_one`, `complete_one`, and `apply_extraction`. An intentional overlapping claim triggers `no_bitemporal_overlap` and rolls back. Retry commits the eighth claim. Duplicate enqueue and completion replay leave one evidence-linked claim per turn. The separate synthetic study covers 4,000 rows and eight HNSW queries with minimum recall 0.90. |
| STAT-UNIT | Statistical tests cover cluster bootstrap, paired permutation, Holm–Bonferroni, Clopper–Pearson, and mechanical H1–H4 decisions. Software verification only. |

## Executed evidence

- Full CI verify at the reviewed parent recorded **5,095 passed and 7 model-asset skips**. The skip names are reconciled in `j7-evidence.md`.
- Focused local slow-lane and RL-093 tests after the mandatory workload correction passed **8 tests with 0 skips**.
- The synthetic RL-093 timing observation was worker P50/P95 `1731.187/1733.417 ms` on the development host. Timing is host-dependent development evidence.
- The synthetic HNSW comparison used eight deterministic queries and a minimum recall threshold of 0.90.

## Remaining human review

INV-1’s archived provenance exception requires methodology and engineering review. The mandatory LOAD-CONC evidence is now present and requires the same review. J7 remains unsigned pending the required reviewers and any dated supervisor waiver for accepting a mandatory row with a limitation.

## Explicit non-claims

This report does not claim J7 or J8 approval. It does not freeze D-09 through D-14, D-21, or D-22. It does not authorize `own_P` test access. It does not create a `PilotFreeze` envelope or one-shot claim.

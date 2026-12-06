# W5 closure record — #75

Every row names something checkable: a file, a command, a count. Where a requirement is **not** met, the row says so
and names the record that resolves it; nothing here is ticked on prose.

**Scope of this closure.** The W5 *measurement* gates, their evidence, the governance decisions that release them for
internal use, and the cleanup. It does **not** claim an independently custodied or independently reviewed release; that
claim is deliberately left unmade (OD-4, `V2-D137`).

## Gates

| # | Criterion | What proves it | Result |
| --- | --- | --- | --- |
| 1 | G5 statistical conjunction | `reports/w5/g5_v8_p_scores.json.gz` — `decision.conditions` | **12/12 true**, `undefined = []`, `adverse = []` |
| 2 | G5 effect and interval | same archive, `paired_precision` | `+0.5235`, 95% CI `[0.5018, 0.5447]`, 328 pos / 0 neg / 41 ties over 369 paired |
| 3 | G5 significance | same archive, `paired_precision.sign_flip` | raw `p = 9.9999e-06` (Monte Carlo, 0/100,000 extreme), Holm `S9 = 4.99995e-05`, `S10–S13 = 1.0` |
| 4 | False admission rate | same archive, `candidate_far` | **0 false of 369 verified admissions**; incidence **0 affected of 384**; ratio upper `0.048667 <= 0.05` |
| 5 | One revision per edition — **scoped** | `reports/w5/g5_v8_commitment.json`; per-cell records carry no revision | `revision = a272ee6…` is the `HEAD` named at commitment time, and no edit touched the evaluation or source trees before scoring; this establishes one *tree*, not the revision each publisher process ran |
| 6 | Commitment precedes the sealed read | `g5_v8_commitment.json` time `00:57:51Z`, `g5_v8_summary.json.gz` `scored_utc 00:57:55Z`, and the scorer's program order (`w5_confirmatory.py` requires the commitment before opening the sealed file) | commitment 4 s before scoring completed; the first sealed read is bounded by those two timestamps and enforced by program order, not by an independent access log |
| 7 | Partitions unchanged since commitment | `python3 scripts/w5_deciding_editions.py --run-dir ~/.w5-run/p10` (the script is not executable; run it through the interpreter) | public `768c8656…` and sealed `1630b61a…` **both re-hash** to the committed digests |
| 8 | G5b conjunction | `reports/w5/confirmatory_v3_u.json.gz`, `decisions.suites.U` | **11/11 true**, `undefined = []`, `adverse = []` |
| 9 | G5b coverage | same archive, `cells.U` | 504 expected / 504 observed / 504 predicted / 0 failed; 34,272 rows = 504 × 68 |
| 10 | G5b commitment precedes the sealed read | `commitments.U.time 19:41:05Z` vs `scored_utc 19:41:15Z`, same program-order guarantee | 10 s before scoring completed; bounded and enforced, no access log |
| 11 | P's bounds independent of the scorer implementation | Clopper–Pearson by bisection on the binomial tail, recomputed by an independent reviewer | reproduces `0.009560` and `0.048667` exactly; one affected scenario gives `0.070775` and fails. **P only** — U's per-user scores are gone |
| 12 | Committed cohort re-scores identically under the final scorer | re-score of a copy of `own_P_prospective_v8`, reproduced independently twice (`reports/w5/g5_v8_p_scores.json.gz` byte-identical) | decision, estimate, `candidate_far`, `F3`, slot counts and all digests byte-identical. **P only** |

## Requirements that are not met, and what resolves them

| # | Requirement | State | Resolved by |
| --- | --- | --- | --- |
| 13 | Gate G-TS (signed `PilotFreeze` at a git tag before the run, `V2-D42`) | **NOT MET** for both deciding editions, and not retrofittable | `V2-D136` records a retrospective partition attestation with `gts_gate_satisfied: false`; owner accepts the weaker evidence in OD-4 |
| 14 | U v2 retained pre-commitment bytes (`V2-D134`) | **NOT MET** — partition bytes absent; **when and how they went is unknown** and this record does not claim a cause. A same-name later generation was never scored | recorded as a defect in OD-2 and OD-4, stated wherever G5b is cited |
| 15 | Signed observer attestation | **NOT MET** — `observer_allowed_signers_sha256 = 0000…0000`; runner called `_score` directly | recorded in OD-4; not claimed anywhere |
| 16 | Independent methodology-owner / supervisor eligibility sign-off | **DID NOT OCCUR** (one human exists) | criterion **amended** for internal closure under `V2-D135`; `#343` determined on the quarantine + disjoint-seed basis |
| 17 | Per-suite Project Owner authorization **before the first restricted read** | **NOT MET as required.** OD-1 and OD-2 are retrospective **acceptances of completed measurements**, not execution authority issued beforehand. The gate matrix asks for authorization before the read; nothing in this record supplies it | recorded honestly rather than relabelled; `V2-D135` amends eligibility for internal closure only |
| 18 | Strict `w5_release_package` verification | **NOT SATISFIED** by construction (needs independent custodian, ACL snapshot, access ledger, three reviewer trust paths) | `V2-D137`: not populated with plausible values; the package is honestly rejected |

| 28 | #75 §5 import-boundary and role checks (Tier B used only `API_V2.md`) | `apps/api/tests/test_memory_inspector_client.py` (fails if the agent's client sends the inspector token); engine suite | the tier separation is enforced by test, not by convention: the agent path is Tier B and cannot delete, adjudicate or export. Unchanged by this closure |

## Evidence integrity and cleanup

| # | Criterion | What proves it | Result |
| --- | --- | --- | --- |
| 19 | Evidence references resolve | `python scripts/check_evidence.py $(find reports -name "*.md")` | 139 references, **0 unresolved** |
| 20 | Tracker audit | `python scripts/audit_w5_tracker.py` | **36 paths named, 35 resolve, 1 unresolved** (`release_metadata.json`, already recorded lost); 14/14 cited tests exist |
| 21 | Signatures verify | `evaluation/pilot/deciding_editions/verification.txt` | **12/12** `Good "w5-decision" signature` |
| 22 | No credentials in git history or objects | every blob in `git rev-list --objects --all`, matched against `sk-ptw-…`, `AQ.Ab8RN6…` and `BEGIN OPENSSH PRIVATE KEY` | 15,797 objects, **none**. Scoped claim: ignored working-tree `.env` files do hold live credentials (repo root `.env` lines 13 and 19, `core/memory-engine/.env:2`, `tools/demo/.env.demo:2`); they are untracked and were not created by this work |
| 23 | Ephemeral keys destroyed (executor's assertion) | `~/.w5-owner/*.key` shredded after the final signature, at closure; directory removed | no private key remains, and `../../evaluation/pilot/deciding_editions/verification.txt` verifies from the public keys alone |
| 24 | Old containers inspected before any deletion | `reports/w5/custody_rehearsal_inventory.json` | `w5-custody-pg` holds a schema rehearsal (`edition='real'`, 0 commitments, 0 predictions), **not** the missing custody ledger, so the freeze record's "not located" stands and nothing decisive is lost by keeping it; its Docker logs are unique to it and would be lost on removal, so it is **retained** with a read-only copy at volume `w5-custody-archive-20261206`. `w5-publisher-invented`, `w5-pref-check-db-1` and `w5-review-364-db-1` are earlier-session test databases, also retained rather than deleted unexamined. |
| 25 | No run left running | `systemctl --user list-units 'w5-*'`; `docker ps` | no `w5-*` units; my `w5-owner-pg` removed |

## Governance

| # | Criterion | What proves it | Result |
| --- | --- | --- | --- |
| 26 | Decisions recorded with provenance | `PLAN/V2/DECISIONS_V2.md` `V2-D135`–`V2-D138` | delegated owner decisions; explicitly not independent human review |
| 27 | W6 readiness | `OD-5`, `V2-D138` | **ready on measurement** — G-TS unmet, U retention missing, observer unsigned and eligibility amended are listed as accepted limitations, not resolved; the kickoff remains the owner's separate decision |

## What the repository cannot establish

Six claims rest on the executor's account rather than on repository evidence, and are listed rather than implied: the
2026-12-06 owner delegation (its text lives in the session), the destruction of the private keys, the historical absence
of a signed `PilotFreeze`, the provenance of the host-local partitions, the first sealed read's time, and the host
cleanup itself. The full table is in `../../evaluation/pilot/W5_OWNER_DECISIONS.md`.

## What this closure does not claim

- Independent human review, independent custody, third-party observation, or an externally issued invoice.
- That W5's evidence could support a release requiring independent custody. It could not; re-execution would be required.
- That `own_P_prospective_v7` is superseded. It stays adverse and is not re-scored.
- That gate G-TS passed. It did not, and the record says so on every artifact that could be misread.

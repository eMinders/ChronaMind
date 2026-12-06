# W5 tracker audit and W6 readiness

**W5's measurement gates are met. G5 passed on `own_P_prospective_v8` and G5b on `own_U_prospective_v2`,
both prospective, both at a single revision. W6 entry is a Project Owner decision, not a measurement
question any more; the one thing this record cannot supply is independent review.**

| Gate | Status | Where |
| --- | --- | --- |
| G5 abstraction precision | **MET** — 12/12 conditions, `FAR_τ` **0 false of 369 verified admissions** (incidence 0 affected of 384), ratio upper `0.048667 <= 0.05`; owner decision OD-1 | `reports/w5/confirmatory_v8.md`, `evaluation/pilot/W5_OWNER_DECISIONS.md` |
| G5b personalization utility | **MET** — 11/11 conditions, 504/504 cells — **`cited_only`: U v2's partition bytes are gone, so its split cannot be re-hashed** | `reports/w5/confirmatory_v3.md`, OD-2 |
| Provenance of the actor | **Delegated AI execution** (`V2-D130`) | not independent human review; recorded as such everywhere it is claimed |
| Eligibility sign-off (#343) | **Amended, not met** — independent sign-off did not occur | `V2-D135`, OD-3 |
| Per-suite authorization | **Recorded** as delegated owner decisions OD-1 and OD-2 | not an independent authorization |

Audit is reproducible: `uv run python scripts/audit_w5_tracker.py`.

## Audit method

The audit does not restate the tracker. It resolves every file path and test identifier the gate
matrix names, checks that each named test exists in the repository, re-derives the published numbers
from the JSON evidence where that evidence is machine-readable, and refuses to count a claim it
cannot resolve.

## Findings

| Check | Result |
| --- | --- |
| Artifact paths named in the gate matrix | 35 named, 34 resolve |
| Test identifiers named in the gate matrix | 14 named, 14 exist |
| G5 v2 decision, re-derived from `reports/w5/g5_prospective_report.json` | `status = "success"` — matches the matrix |
| G5 IID rehearsal authorization, re-derived from `g5_iid_rehearsal_n512.json` | `release_authorized = false`, `evidence_scope = development_engineering_rehearsal` — matches |
| G5b change rehearsal, re-derived from `g5b_change_rehearsal_n24.json` | `release_authorized = false`, `evidence_scope = development_engineering_rehearsal` — matches |
| Premature completion phrasing (`w5 complete`, `all gates met`, `g5 passed`) | none present |

**The single unresolved path is `release_metadata.json`, and its absence is already the record's own
finding.** The artifact-recovery audit in the gate matrix states that the signed release packages were
absent from every location searched. The path is retained deliberately: deleting it from the text
would hide the loss rather than record it.

Three apparent defects in the first pass of this audit were faults in the audit tool, not in the
repository: the resolver did not look in `evaluation/pilot/` for artifacts cited by bare filename, the
test matcher missed `async def`, and the rehearsal authorization flag is nested under `decision`
rather than at the top level. Each was corrected before the table above was produced. A reader
re-running the tool gets these results, not the first pass.

## Gate status as it actually stands

| Gate | Status | What is missing |
| --- | --- | --- |
| G5 abstraction precision | **MET under OD-1** | 384/384 cells, commitment over 6,912 rows before the sealed read, 12/12 conditions, zero false admissions. Edition-specific record now exists (`evaluation/pilot/W5_DECIDING_EDITIONS.md`) with a retrospective partition attestation (`../../evaluation/pilot/deciding_editions/P.split_attestation.json`, verdict **verified**: both partitions re-hash to the committed digests and the committed grid is complete). It is **not** gate G-TS: `V2-D42` requires a signed `PilotFreeze` before the run, and the attestation carries `gts_gate_satisfied: false`. Per-suite owner authorization recorded as OD-1. |
| G5b personalization utility | **MET on measurement; preservation defect** | Nothing further to *measure* — 504/504 cells, 11/11 conditions, 6/6 UM8 regime checks, both UM10 increments. What is missing is not evidence but provenance: independent eligibility review (amended under `V2-D135`) and per-suite authorization (OD-2). Separately, **U v2 fails `V2-D134`'s retained-bytes requirement** and cannot be re-hashed; that travels with every citation. Latest: `status = "success"`, 11/11 conditions, 504/504 cells, commitment taken before the sealed read (`reports/w5/confirmatory_v3.md`). |
| G-TS (J5 split integrity, `PilotFreeze`) | **NOT MET for either deciding edition; not retrofittable** | P v8: public `768c8656…` and sealed `1630b61a…` both re-hash to the values committed at `00:57:51Z`, before the sealed read; 384 distinct clusters; 6,912 rows. U v2: partitions deleted in cleanup and a same-name later generation (`95eb07da…`) never scored, so integrity is recorded by its commitment and not re-verifiable — stated wherever G5b is cited. |
| Custody, release verification, one-shot claims | Passing for the enrolled editions | The original signed observer transcripts and release packages remain unrecoverable; recorded, not repaired. |
| Provenance of the actor | **Delegated AI execution** (`V2-D130`) | Not independent human review, and the record says so in the same words every time it is claimed. |

## What W6 actually needs, and what it can start on

W6 (#76) depends on G5 and G5b. Both pass on prospective editions, and **the owner's W6 readiness finding is now
recorded as OD-5** (which expressly does not start W6) under the single-owner governance model (`V2-D135`, `V2-D138`). The eligibility question is
resolved by owner determination on AI-performed review, recorded as non-independent (`OD-3`); it no longer waits on
a reviewer the project does not have. No
engineering or measurement work is outstanding for entry.

What W6 can do meanwhile without pre-empting its gate:

- **`C-030` meta-memory** and **`R-013` cost/latency/quality frontier** are instrument work. They
  change no gate criterion and are cheap to prepare.
- **`R-012` cognition ablation matrix** depends on a working Suite P edition, so it inherits the
  provider blocker: the ablation multiplies the call count by the number of configurations.
- **`R-010`/`R-011`** are substrate and transfer experiments and are independent of G5's provider
  problem.

What W6 must not do: report a frontier or an ablation table as if it rested on a scored G5.

## The provider requirement — resolved, and how

The blocker this tracker recorded was capacity: a single key served ~3-5 accepted calls per minute and refused the
rest, so a 384-scenario edition needed 30-45 hours (`reports/w5/g5_v6_provider_capacity.json.gz`). It was resolved
by provisioning, not by code: **ten independent chat keys and three embedding keys from separate projects**, measured
at **139 accepted calls per minute with zero refusals** against 5.1/min and 58% refusals on one key. The v8 edition
published in roughly 70 minutes.

That answer depends on credentials held outside the repository. A future edition without them inherits the old
bottleneck, and no part of this repository can grant itself capacity.

## Honest limits of this audit

It verifies that the tracker's citations resolve, that its tests exist, and that three published
numbers re-derive from their evidence. It does not re-derive the statistics themselves, does not
re-verify the archived signatures (the material is unrecoverable, as recorded), and does not replace
independent review of the methodology. A clean audit is a statement about internal consistency, not about whether the gates are met. G5's
statistical conjunction **is** met (`confirmatory_v8.md`); its edition-specific release evidence is not.

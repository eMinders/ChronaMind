# W5 tracker audit and W6 readiness

**W5's measurement gates are met. G5 passed on `own_P_prospective_v8` and G5b on `own_U_prospective_v2`,
both prospective, both at a single revision. W6 entry is a Project Owner decision, not a measurement
question any more; the one thing this record cannot supply is independent review.**

| Gate | Status | Where |
| --- | --- | --- |
| G5 abstraction precision | **MET** — 12/12 conditions, `FAR_τ = 0/384`, ratio upper `0.048667 <= 0.05` | `reports/w5/confirmatory_v8.md` |
| G5b personalization utility | **MET** — 11/11 conditions, 504/504 cells | `reports/w5/confirmatory_v3.md` |
| Provenance of the actor | **Delegated AI execution** (`V2-D130`) | not independent human review; recorded as such everywhere it is claimed |
| Eligibility sign-off (#343), per-suite authorization | **Outstanding, external** | no measurement can produce them |

Audit is reproducible: `uv run python scripts/audit_w5_tracker.py`.

## Audit method

The audit does not restate the tracker. It resolves every file path and test identifier the gate
matrix names, checks that each named test exists in the repository, re-derives the published numbers
from the JSON evidence where that evidence is machine-readable, and refuses to count a claim it
cannot resolve.

## Findings

| Check | Result |
| --- | --- |
| Artifact paths named in the gate matrix | 31 named, 30 resolve |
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
| G5 abstraction precision | **MET** | Nothing missing: 384/384 cells, commitment over 6,912 rows before the sealed read, 12/12 conditions, zero false admissions (`reports/w5/confirmatory_v8.md`). |
| G5b personalization utility | **MET** | Nothing measured. What remains is provenance: independent eligibility review and per-suite authorization, not evidence. Latest: `status = "success"`, 11/11 conditions, 504/504 cells, commitment taken before the sealed read (`reports/w5/confirmatory_v3.md`). |
| G-TS (J5 split integrity, `PilotFreeze`) | Passed for the enrolled editions | Nothing new for W6. |
| Custody, release verification, one-shot claims | Passing for the enrolled editions | The original signed observer transcripts and release packages remain unrecoverable; recorded, not repaired. |
| Provenance of the actor | **Delegated AI execution** (`V2-D130`) | Not independent human review, and the record says so in the same words every time it is claimed. |

## What W6 actually needs, and what it can start on

W6 (#76) depends on G5 and G5b. Both pass on prospective editions. **What remains is a recorded Project
Owner decision on W6 entry**, plus the independent eligibility review that no measurement can supply. No
engineering or measurement work is outstanding for entry.

What W6 can do meanwhile without pre-empting its gate:

- **`C-030` meta-memory** and **`R-013` cost/latency/quality frontier** are instrument work. They
  change no gate criterion and are cheap to prepare.
- **`R-012` cognition ablation matrix** depends on a working Suite P edition, so it inherits the
  provider blocker: the ablation multiplies the call count by the number of configurations.
- **`R-010`/`R-011`** are substrate and transfer experiments and are independent of G5's provider
  problem.

What W6 must not do: report a frontier or an ablation table as if it rested on a scored G5.

## The one external requirement

A completion provider that admits concurrent requests. Measured, the only available endpoint serves
~3–5 accepted calls per minute and refuses the rest immediately, so a 384-scenario edition needs 30–45
hours of provider time (`reports/w5/g5_v6_provider_capacity.json.gz`). Every defect this wave could fix
in code has been fixed; the remaining obstacle is capacity, and capacity is not something a
repository can grant itself.

## Honest limits of this audit

It verifies that the tracker's citations resolve, that its tests exist, and that three published
numbers re-derive from their evidence. It does not re-derive the statistics themselves, does not
re-verify the archived signatures (the material is unrecoverable, as recorded), and does not replace
independent review of the methodology. A clean audit is a statement about internal consistency, not
about whether the gates are met — G5 is not.

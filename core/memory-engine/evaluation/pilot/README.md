# Pre-W5 PilotFreeze preparation package

This directory prepares the technical inputs for gates J7/J8 and the one-shot `own_P` confirmatory claim. It contains no signed `PilotFreeze`, no confirmatory results, and no one-shot claim.

## Current status

| Requirement | Evidence | Status |
|---|---|---|
| W4 merged | PR #322, merge commit `faf723cf95753527b255e3da6ac29c7a4c14800f` | Complete |
| G4 development floor | `reports/w4/g4_dev.json` | Complete with limitation documented below |
| G4b instrument validity | `reports/w4/check_g4b.py` and public-event oracle checks | Complete |
| G-TS J5 integrity | `python scripts/check_test_split_gate.py` | Complete |
| Frozen `own_P` split | `research/benchmarks/splits/own_P.yaml` and `own_P/MANIFEST.txt` | Complete |
| J7 testing matrix evidence | Existing V2 gate and regression evidence, plus the RL-093 study | Technical evidence prepared, human review pending |
| J8 development pilot parameters | [`PARAMETERS.md`](PARAMETERS.md) | Technical record prepared, dev measurements pending |
| Confirmatory claim | [`OWN_P_CONFIRMATORY_CLAIM.md`](OWN_P_CONFIRMATORY_CLAIM.md) | Draft, unsigned, unused |
| Signed human-readable freeze list | `evaluation/runs/pilot/FREEZE_LIST.md` | Missing genuine signatures |
| Tagged `PilotFreeze` envelope | `evaluation/pilot_freeze.json` | Missing genuine signatures and tag |
| One-shot claim | Created by `evaluation.harness.guard.claim_test_run` immediately before an authorized run | Intentionally absent |

## Approval process

1. Review this complete package without opening any confirmatory split content.
2. Confirm the development-only parameter record and J7 matrix evidence.
3. Obtain three distinct genuine sign-offs for `methodology_owner`, `project_lead`, and `supervisor` under the `PilotFreeze` contract.
4. Commit the signed `evaluation/runs/pilot/FREEZE_LIST.md` and `evaluation/pilot_freeze.json` with exact SHA-256 values.
5. Create the recorded git tag and verify the envelope, freeze list, and split file bytes at that tag.
6. Keep the one-shot claim absent until immediately before the separately authorized confirmatory execution.

The authorization code rejects missing, placeholder, duplicate, future-dated, untagged, or hash-mismatched sign-offs. An unsigned preparation package must never be accepted by `authorize_run`.

## Research limitations carried into W5

G4 reported 0 false admissions across 100 null scenarios and a scenario-level one-sided 97.5% Clopper–Pearson upper bound of `0.0362166926`. The candidate-conditioned false-admission bound is undefined because zero candidates crossed the verification threshold. W5 must report scenario-level and candidate-conditioned denominators separately. A zero denominator is `undefined`, never `0%`.

Development evidence establishes instrument mechanics. It does not establish confirmatory precision, personalization utility, production representativeness, or generalization beyond the generated scenario families.

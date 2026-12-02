# Pre-W5 PilotFreeze preparation package

This directory prepares the technical inputs for gates J7/J8 and the one-shot `own_P` confirmatory claim. It contains no signed `PilotFreeze`, no confirmatory results, and no one-shot claim.

## Current status

| Requirement | Evidence | Status |
|---|---|---|
| W4 merged | PR #322, merge commit `faf723cf95753527b255e3da6ac29c7a4c14800f` | Complete |
| G4 development floor | `reports/w4/g4_dev.json` | Complete with limitation documented below |
| G4b instrument validity | `reports/w4/check_g4b.py` and public-event oracle checks | Complete |
| G-TS J5 integrity | `python scripts/check_test_split_gate.py` | Complete |
| `own_P` eligibility | [`OWN_P_QUARANTINE.md`](OWN_P_QUARANTINE.md), issue #343 | Existing split quarantined from future confirmatory use |
| J7 testing matrix evidence | Existing V2 gate, regression evidence, RL-093 study and [`PRE_W5_INTERNAL_REVIEW.md`](PRE_W5_INTERNAL_REVIEW.md) | Internal self-review complete, independent approval not claimed |
| J8 development pilot parameters | [`PDP-1_PROTOCOL.md`](PDP-1_PROTOCOL.md), [`pdp1_measurements.json`](pdp1_measurements.json) | Redesigned provider-free development scope complete, registered external claims retired |
| Confirmatory claim | [`OWN_P_CONFIRMATORY_CLAIM.md`](OWN_P_CONFIRMATORY_CLAIM.md) | Specified for review, unsigned, subject to #343 eligibility disposition |
| Signed human-readable freeze list | `evaluation/runs/pilot/FREEZE_LIST.md` | Missing genuine signatures |
| Tagged `PilotFreeze` envelope | `evaluation/pilot_freeze.json` | Not required for PDP-1 and remains required for future confirmatory work |
| One-shot claim | Created by `evaluation.harness.guard.claim_test_run` immediately before an authorized run | Intentionally absent |

## Reproduce the engineering smoke evidence

From `core/memory-engine`, run `uv run python -m evaluation.pilot.measurement > /tmp/rl100-smoke.json` and `cmp /tmp/rl100-smoke.json evaluation/pilot/engineering_smoke.json`. The default seed is 42. The command generates its observations in memory and accepts only a synthetic seed. The report records raw toy observations, selector arguments and outputs, the model stub, configuration and SHA-256 digests of the observations, configuration and Python sources.

The toy report remains engineering smoke evidence. The redesigned PDP-1 report provides deterministic synthetic paired records and token counts under its stated whitespace-delimited local accounting rule for the replacement development scope. Neither report establishes LongMemEval, Graphiti, provider, own_P or confirmatory claims.

## Inspect the unsigned review record

From `core/memory-engine`, run `python -m evaluation.pilot.review`. The validator checks the review state and SHA-256 of the allowlisted review inputs, including the delegated internal review. The record is [unsigned_review.json](unsigned_review.json). A successful check establishes consistency of those files. The Project Owner-delegated PDP-1 scope and #343 quarantine decision are recorded. The validator does not create a signed PilotFreeze or authorize protected confirmatory work.

## Approval process

1. Review this complete package without opening any confirmatory split content.
2. The existing own_P split is quarantined under #343. PDP-1 does not require a confirmatory eligibility decision.
3. The three-role `PilotFreeze` remains mandatory for any future protected test-split execution.
4. Keep the one-shot claim absent until a future separately authorized confirmatory protocol exists.

The authorization code rejects missing, placeholder, duplicate, future-dated, untagged, or hash-mismatched sign-offs. An unsigned preparation package must never be accepted by `authorize_run`.

## Safe verification while eligibility is under review

From `core/memory-engine`, run `bash scripts/check_pre_w6.sh` for the source-only design rehearsal and paired-runner controls. The script uses the project interpreter from `uv` when available and otherwise accepts `python` or `python3`. It does not read protected inputs or authorize a confirmatory run.

`.github/workflows/prew5-safe.yaml` runs provider-free pilot, guard, statistics and repository checks plus API and Studio checks. It deliberately excludes frozen-split regeneration, benchmark-source loading and confirmatory execution. The full engine workflow remains a separate restricted-data authorization boundary.

## Research limitations carried into W5

G4 reported 0 false admissions across 100 null scenarios and a scenario-level one-sided 97.5% Clopper–Pearson upper bound of `0.0362166926`. The candidate-conditioned false-admission bound is undefined because zero candidates crossed the verification threshold. W5 must report scenario-level and candidate-conditioned denominators separately. A zero denominator is `undefined`, never `0%`.

Development evidence establishes instrument mechanics. It does not establish confirmatory precision, personalization utility, production representativeness, or generalization beyond the generated scenario families.

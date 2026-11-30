# W5 execution and readiness plan

**W5 kickoff is on hold.** The Project Owner and Team Lead authorized development-only pre-W5 preparation and reserved W5 kickoff for a separate instruction after review. Tracker #75 links all thirteen implementation issues. Issue #325 closed the package-preparation task. J7 review is tracked in #340, J8 measurements in #342, and the independent decision on held-out `own_P` eligibility in #343.

## Purpose and boundary

W5 implements the cognition runtime and evolving user model defined in `ROADMAP_V2.md` §8. Every Tier-B component remains a client of the public `Engine.call` API. W5 does not add privileged engine imports, direct database access, or shortcuts around RLS, provenance, temporal predicates, deletion closure, channel routing, audit, or statistical admission.

The plan is preparation and dependency ordering only. No W5 runtime, test-split evaluation, or confirmatory claim begins from this document.

## Verified prerequisites

| Prerequisite | Evidence | Status |
|---|---|---|
| W4 merged to `main` | PR #322, merge commit `faf723cf95753527b255e3da6ac29c7a4c14800f` | Pass |
| G4 null-suite floor | `reports/w4/g4_dev.json`, final replay at `2cdd0b7`, 0/100 threshold-qualified false admissions, scenario CP upper `0.0362166926` | Pass on development split |
| G4b instrument validity | `reports/w4/check_g4b.py`, public-event own_U recovery 20/20 | Pass |
| G-TS frozen-split integrity | `scripts/check_test_split_gate.py`, all nine frozen split files and coverage | Pass, confirmatory authorization still absent |
| Tier-A deletion substrate | `ROADMAP_V2.md` E-037, merged implementation and integration evidence | Pass |
| W4 statistical parameters | `V2-D30`, `V2-D31`, `V2-D34` | Resolved |
| W5 retention decision | `V2-D14` | Resolved |
| RL-093 slow-lane contention and HNSW | `tests/integration/test_slow_lane_concurrency_db.py`, `tests/integration/test_concurrency_and_hnsw.py`, issue #339 | Pass, eight slow-lane workers across two users and a descriptive synthetic HNSW comparison |
| J7 testing-matrix review | `tests/integration/report.md`, issue #340 | Technical evidence prepared, human sign-off required |
| Held-out `own_P` eligibility | Manifest access and split regeneration during pre-W5 verification, issue #343 | Independent methodology-owner and supervisor decision pending |
| Confirmatory test authorization | Signed `PilotFreeze`, eligible split and one-shot claim immediately before separately authorized execution | Pending |
| Project Owner W5 authorization | W5 tracker #75 and child issues #326–#338 | **Required before implementation** |

The development evidence does not authorize reading frozen confirmatory test data. G-TS is structurally green, RL-093 is complete, and the J7 technical report is assembled. J7 human review, J8 development parameter measurements, and signed `PilotFreeze` requirements remain applicable before G5 or G5b claims.

## Dependency order

```text
C-020 semantic candidate generation
  └── C-021 statistical verifier
        ├── C-022 statement renderer
        ├── C-023 reflection scheduler
        ├── C-026 refutation path
        ├── UM-010 user-model inference
        │     └── UM-011 facet routing and trust ladder
        ├── UM-012 sticky dissent
        │     └── UM-015 X-nosticky control
        ├── UM-013 facet decay
        ├── UM-014 protected-attribute deny-list
        └── C-025 contradiction watcher

C-027 cognition cost accounting is wired with every cognition-producing path and feeds G6.
```

## Implementation breakdown

| Order | Task | Ownership boundary | Acceptance evidence |
|---:|---|---|---|
| 1 | `C-020` | Semantic clustering, LLM proposal, blind evidence scoring, deterministic recall arms | Public-API-only import test, proposal/reason separation, paraphrase and multilingual candidate coverage |
| 2 | `C-021` | Ledger counting, CP admission, dependence, multiplicity, refutation attempts | Engine/evaluation agreement, held-out disjointness, negative controls, public `Engine.call` integration tests |
| 3 | `C-027` | Token and latency accounting per abstraction | Content-free cost records and bounded accounting tests |
| 4 | `C-022` | Render verified predicates with attached bounds and provenance | Predicate/render separation, channel routing, provenance visibility, no bound loss |
| 5 | `C-023` | Trigger, budget, backoff, and always-valid scheduler | Repeated-look validity, budget/idempotency, stale and contradiction triggers |
| 6 | `C-026` | Refute, recover or retire, with complete audit and deletion behavior | Public-entry integration tests for recovery, retirement, dissent, and deletion closure |
| 7 | `UM-010` | Preferences, goals, constraints, context, and decision-pattern inference | Full ledger and facet provenance across own_U noise levels |
| 8 | `UM-011` | Provisional, verified, and decision-support trust routing | Provisional content excluded from facts and decision support, verified expiry enforced |
| 9 | `UM-012` | Sticky dissent and negative constraints | `dissent` through `Engine.call`, scheduler suppression, grounded lifting record |
| 10 | `UM-015` | X-nosticky comparison over `K=7` cycles | Correction persistence comparison and `UM8 = 0` for the sticky path |
| 11 | `UM-013` | Facet decay and re-verification | Stale transition, no silent renewal, half-life policy evidence |
| 12 | `UM-014` | Protected-attribute deny-list | Refusal and conformance tests for every protected facet |
| 13 | `C-025` | Contradiction watcher | Deterministic retirement or confirmation prompt with audit evidence |

## Research gates

- G5 requires G-TS, a signed `PilotFreeze`, a one-shot `own_P` test-split claim, and no confirmatory split reuse.
- G5 requires significantly higher own_P `precision@verified` than `X-freeform`, Holm-adjusted with scenario cluster bootstrap, bounded `FAR_tau`, and refutability evidence.
- G5b requires positive UM5 improvement over `X-nomodel`, UM6 and UM7 improvement over `X-asserted-only`, `UM8 = 0`, bounded stale-harm change, and an earned-intervention UM10 frontier.
- Every negative result and every failed baseline comparison is retained in the evidence record.

## Verification during the pre-W5 hold

Issue #343 records prior manifest access and split regeneration. The methodology owner and supervisor must decide whether `own_P` remains eligible. The G-TS result above is historical. While that review is open, use `make check` at the repository root for the API and `npm ci && npm run check` in `apps/studio` for Studio. The separate `app-engine-boundary` job exercises the live API routes with the engine interpreter and disposable PostgreSQL/pgvector. Its acceptance criterion is zero skips.

For engine checks, select individual cases whose setup and inputs have been verified as synthetic. G-TS, the unrestricted engine suite, and the non-integration subset include repository-data integrity checks. The engine workflow runs G-TS for PRs touching `core/memory-engine/` (including documentation) or `.github/`, for pushes to `main`, and on manual dispatch. Keep verification local while those triggers would run restricted checks.

## W5 lane closure checks after authorization

```text
ruff check and format check
pyright
engine source identity
plan references, status audit, and plan coverage
statistics checker and G-TS
non-integration engine tests
full PostgreSQL integration suite
API and Studio suites
public API import-boundary and role checks
```

## Issue sequence

- Pre-W5 PilotFreeze package preparation: [#325](https://github.com/eMinders/ChronaMind/issues/325)
- RL-093 substrate study: [#339](https://github.com/eMinders/ChronaMind/issues/339)
- J7 testing-matrix review: [#340](https://github.com/eMinders/ChronaMind/issues/340)
- `C-020`: [#326](https://github.com/eMinders/ChronaMind/issues/326)
- `C-021`: [#327](https://github.com/eMinders/ChronaMind/issues/327)
- `C-027`: [#328](https://github.com/eMinders/ChronaMind/issues/328)
- `C-022`: [#329](https://github.com/eMinders/ChronaMind/issues/329)
- `C-023`: [#330](https://github.com/eMinders/ChronaMind/issues/330)
- `C-026`: [#331](https://github.com/eMinders/ChronaMind/issues/331)
- `UM-010`: [#332](https://github.com/eMinders/ChronaMind/issues/332)
- `UM-011`: [#333](https://github.com/eMinders/ChronaMind/issues/333)
- `UM-012`: [#334](https://github.com/eMinders/ChronaMind/issues/334)
- `UM-015`: [#335](https://github.com/eMinders/ChronaMind/issues/335)
- `UM-013`: [#336](https://github.com/eMinders/ChronaMind/issues/336)
- `UM-014`: [#337](https://github.com/eMinders/ChronaMind/issues/337)
- `C-025`: [#338](https://github.com/eMinders/ChronaMind/issues/338)

`C-020` is the first W5 implementation task after separate Project Owner kickoff authorization under tracker #75. The signed `PilotFreeze`, an eligible split, and a one-shot claim immediately before separately authorized execution govern the confirmatory run.

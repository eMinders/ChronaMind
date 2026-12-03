# W5 execution and readiness plan

**W5 implementation is complete; prospective G5 and G5b results are PROVISIONAL under `V2-D130` pending independent eligibility sign-off and separate per-suite Project Owner authorization.** All thirteen implementation issues (#326–#338) closed in PR #350. Issue #340 closed J7 through delegated internal review, issue #342 closed J8 for the synthetic PDP-1 scope, and issue #343 recorded pre-W5 manifest access and split regeneration on historical `own_P`, retiring that split from confirmatory use. Under Project Owner delegated autonomous authorization (`V2-D130`), fresh prospective editions `own_P_prospective_v2` (G5) and `own_U_prospective_v1` (G5b) completed end-to-end through signed offline release verification, TLS custody, observer signing, and sealed scoring (`reports/w5/g5_prospective_report.json`, `reports/w5/g5b_prospective_report.json`, `reports/closure/75-w5-gates.md`). Because no independent methodology-owner/supervisor eligibility decision or separate externally recorded per-suite Project Owner authorization is yet attached, G5 and G5b remain **provisional** rather than unconditionally met.

## Purpose and boundary

W5 implements the cognition runtime and evolving user model defined in `ROADMAP_V2.md` §8. Every Tier-B component remains a client of the public `Engine.call` API. W5 does not add privileged engine imports, direct database access, or shortcuts around RLS, provenance, temporal predicates, deletion closure, channel routing, audit, or statistical admission.

Runtime implementation and development verification follow the issue contracts below. Confirmatory execution requires its own prospective protocol and approvals.

## Verified prerequisites

| Prerequisite | Evidence | Status |
|---|---|---|
| W4 merged to `main` | PR #322, merge commit `faf723cf95753527b255e3da6ac29c7a4c14800f` | Pass |
| G4 null-suite floor | `reports/w4/g4_dev.json`, final replay at `2cdd0b7`, 0/100 threshold-qualified false admissions, scenario CP upper `0.0362166926` | Pass on development split |
| G4b instrument validity | `reports/w4/check_g4b.py`, public-event own_U recovery 20/20 | Pass |
| G-TS frozen-split integrity | `scripts/check_test_split_gate.py`, all nine frozen split files and coverage | Historical integrity pass before quarantine |
| Tier-A deletion substrate | `ROADMAP_V2.md` E-037, merged implementation and integration evidence | Pass |
| W4 statistical parameters | `V2-D30`, `V2-D31`, `V2-D34` | Resolved |
| W5 retention decision | `V2-D14` | Resolved |
| RL-093 slow-lane contention and HNSW | `tests/integration/test_slow_lane_concurrency_db.py`, `tests/integration/test_concurrency_and_hnsw.py`, issue #339 | Pass, eight slow-lane workers across two users and a descriptive synthetic HNSW comparison |
| J7 testing-matrix review | `tests/integration/report.md`, issue #340 | Closed on delegated internal technical review |
| Held-out `own_P` eligibility | Manifest access and split regeneration during pre-W5 verification, issue #343 | Existing split retired from confirmatory use under the current protocol |
| Confirmatory test authorization | Signed `PilotFreeze`, eligible split and one-shot claim immediately before separately authorized execution | Delegated provisional execution completed (`V2-D130`, `W5_PROSPECTIVE_FREEZE.md`); awaiting Project Owner final review and sign-off |
| Project Owner W5 authorization | W5 tracker #75 and child issues #326–#338 | Granted for W5 development |

The historical G-TS result establishes byte integrity only. A future confirmatory replacement requires prospective generation, an independent access ledger, an eligible split, genuine freeze signatures and separate execution authorization. See `evaluation/pilot/OWN_P_QUARANTINE.md` and `evaluation/pilot/PDP-1_PROTOCOL.md`.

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

## Development verification

Use the required pull-request workflows for engine static checks, PostgreSQL integration, application boundaries, API and Studio. The separate `app-engine-boundary` job exercises live API routes with the engine interpreter and disposable PostgreSQL/pgvector and requires zero skips. Run the safe engine selections in `.github/workflows/custom-memory-engine.yaml`. Restricted CI verification remains disabled. The prospective protocol and delegated run are recorded in `evaluation/pilot/`. Independent reviewers must resolve the sampling, change-exposure and observer-provenance findings in [the gate record](../../reports/closure/75-w5-gates.md#methodology-and-release-provenance-for-independent-review).

## W5 lane closure checks after authorization

```text
ruff check and format check
pyright
engine source identity
plan references, status audit, and plan coverage
statistics checker and development-only pilot guards
non-integration and PostgreSQL cases with synthetic or eligible development inputs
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

PR #350 merged the thirteen W5 implementation tasks into `main` at `9ef4750`. Each child issue is closed with its development acceptance record. PR #364 supplies the prospective G5 and G5b evidence (`reports/w5/`, `reports/closure/75-w5-gates.md`) for independent methodology and supervisor eligibility review, reconciliation of the frozen observer evidence, and separate recorded per-suite Project Owner authorization before closure of tracker [#75](https://github.com/eMinders/ChronaMind/issues/75). The [W6 tracker](https://github.com/eMinders/ChronaMind/issues/76) requires both gates on `main` and Project Owner authorization to enter W6.

## Pre-W6 execution sequence

| Order | Required work | Evidence and decision owner |
|---|---|---|
| 1 | Exercise semantic P and each comparator with isolated state on the same public development events. Validate complete prediction grids, refutation, abstention, stale actions, dissent and all UM denominators. Run PostgreSQL, rollback, RLS, deletion and temporal controls. | Engineering supplies immutable test inputs, outputs, source revision and independent implementation review. |
| 2 | Establish prospective sample sizes, admission yield, jointly detectable effects, candidate FAR resolution, stale-action exposure and a priced call envelope. | Methodology owner reviews the development estimates, exchangeability, cluster independence and sensitivity. Project lead verifies provider revision, metering, limits and affordability before cohort creation. |
| 3 | Review sampling and generator specification. Arrange independent custody, partitioned credentials, one shared execution authority and read-once edition claims. Exercise loss, contention and sealed scoring in the designated deployment. | Independent custodian records disjointness, creation and access history. Methodology owner and supervisor adjudicate eligibility independently for each new edition. The historical `own_P` edition remains retired under #343. |
| 4 | Bind exact config, prompts, code, scorer, artifacts, release environment and two separate edition identities to one immutable review package. | Methodology owner, project lead and supervisor sign the same tagged `PilotFreeze`. Project Owner then names the operator, edition, time window and destinations and authorizes each execution. |
| 5 | Claim each authorized edition before the first protected read. Commit every paired prediction before scoring. Preserve failures and all outcomes. | Independent scorer publishes G5 and G5b with denominators, controls, adjusted comparisons and reproducibility records. Tracker #75 can close only after its exit evidence is linked. A valid below-threshold result follows the roadmap failure rule. |

The [prospective protocol](../../evaluation/pilot/W5_PROSPECTIVE_PROTOCOL.md) specifies the estimands and release checklist. The [development access history](../../evaluation/pilot/W5_DEVELOPMENT_ACCESS_RECORD.md) accompanies both eligibility decisions. J7 issue #340 and J8 issue #342 closed for their recorded scopes. The study reviewers must establish how those decisions apply to the new editions.

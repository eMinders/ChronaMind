# W5 execution and readiness plan

**Status:** Ready for authorization only. W5 implementation has not started.

## Purpose and boundary

W5 implements the cognition runtime and evolving user model defined in `ROADMAP_V2.md` §8. Every Tier-B component remains a client of the public `Engine.call` API. W5 does not add privileged engine imports, direct database access, or shortcuts around RLS, provenance, temporal predicates, deletion closure, channel routing, audit, or statistical admission.

The plan is preparation and dependency ordering only. No W5 runtime, test-split evaluation, or confirmatory claim begins from this document.

## Verified prerequisites

| Prerequisite | Evidence | Status |
|---|---|---|
| W4 merged to `main` | PR #322, merge commit `faf723cf95753527b255e3da6ac29c7a4c14800f` | Pass |
| G4 null-suite floor | `reports/w4/g4_dev.json`, final replay at `2cdd0b7`, 0/100 threshold-qualified false admissions, scenario CP upper `0.0362166926` | Pass on development split |
| G4b instrument validity | `reports/w4/check_g4b.py`, public-event own_U recovery 20/20 | Pass |
| G-TS frozen-split integrity | `scripts/check_test_split_gate.py`, all nine frozen split files and coverage | Pass |
| Tier-A deletion substrate | `ROADMAP_V2.md` E-037, merged implementation and integration evidence | Pass |
| W4 statistical parameters | `V2-D30`, `V2-D31`, `V2-D34` | Resolved |
| W5 retention decision | `V2-D14` | Resolved |
| Confirmatory test authorization | Signed `PilotFreeze` and one-shot claim | **Missing** |
| Project Owner W5 authorization | W5 tracker #75 | **Required before implementation** |

The development evidence does not authorize reading frozen confirmatory test data. G-TS is structurally green, but J7/J8 signed `PilotFreeze` requirements remain applicable before G5 or G5b claims.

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

## Required verification before each lane closes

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

## First safe task

`C-020` is the first W5 implementation task after the Project Owner authorizes W5 and the missing signed `PilotFreeze` prerequisites are satisfied. Until then, only plan review, issue reconciliation, and fixture-independent design work may proceed.

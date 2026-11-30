# W4 implementation preparation plan

**Status:** W4 implementation complete, independently audited, and merged through PR #322. Gates passed as documented in [`reports/w4/README.md`](../../reports/w4/README.md).

**Scope decision:** W4 contains **18 tasks**. `UM-016` and `SD-009` are in scope. Both are normative V2 additions recorded in `DECISIONS_V2.md` under `V2-D88` and `V2-D92`, and both already appear in `ROADMAP_V2.md` §7. The earlier 16-task count predates those additions.

## 1. Objective and boundary

W4 builds the measurement instruments required to evaluate abstraction quality and evolving user models. It must produce reproducible suites, metrics, statistical helpers, baselines, and calibration evidence before W5 cognition work begins.

W4 does not implement the W5 cognition runtime, user-model inference, scheduler, reflection worker, or production personalization behavior. It may add test seams and fixtures needed to exercise existing public operations. It must not weaken RLS, temporal constraints, provenance, channel routing, deletion closure, or the statistical admission contract.

The W4 exit gates remain:

- **G4:** the real null suite drives `infer` and `verify` over no-pattern streams, reports scenario-level false-abstraction bounds, reports `FAR_tau`, and passes the declared floor.
- **G4b:** the instruments reproduce their latent structures and hand-computed references, and the baselines fail in their expected dimensions.

`evaluation/suites/admission_calibration.py` is an admission-rule calibration study. It is reusable test infrastructure, but it is not `C-012` and does not satisfy G4.

## 2. Reuse and build audit

| Task | Current basis | Preparation decision | Work remaining |
|---|---|---|---|
| `C-010` | `engine/abstraction_ledger.py`, `engine/statistics.py`, `abstraction_stats` schema, `read_handlers.stats`, and API-wiring tests | Reuse the evidence-derived ledger and already-wired public `stats` path | **Complete in W4-A:** public stats now exposes the complete schema-backed artifact contract, including evidence-generation and counter-search metadata, expiry, verification metadata, staleness, and readable ids without content |
| `C-011` | Seeded benchmark and harness conventions | Build the latent-rule `own_P` generator | Add deterministic event streams, probes, oracle solver, manifests, and split freeze |
| `C-012` | `evaluation/harness`, existing `infer` and `verify` operations | Build from scratch over the public engine path | Add no-pattern streams, controls, scenario scoring, and G4 reporting |
| `SD-001` | `evaluation/stats/abstraction_metrics.py` | Reuse and extend | Add precision at verified status, base-rate comparison, per-facet reliability, and all normative reference cases |
| `SD-002` | `evaluation/stats/admission.py`, `clopper_pearson.py`, Holm helpers | Reuse and extend | Complete the third validity condition and keep evaluation-side and engine-side bounds numerically aligned |
| `SD-003` | SciPy distributions and existing typed statistics models | Build the project-specific hierarchical layer from library primitives | Freeze `mu`/`kappa` policy, define cold-start behavior, and test posterior stability |
| `SD-004` | Existing bootstrap and permutation modules | Build the project-specific temporal and conformal procedures | Add block-aware calibration, ACI, null permutation, and base-rate references |
| `SD-005` | No suitable existing implementation | Build | Define scheduler look sequence, alpha spending or confidence sequence, and repeated-look tests |
| `SD-006` | Admission helper and existing r2 regression control | Reuse and formalize | Preserve the superseded rule only as a named positive control |
| `SD-007` | `scripts/check_statistics.py`, CP validation output, CI conventions | Reuse and complete | Add document-table parsing, `1e-9` checks, CI wiring, and named failure output |
| `SD-008` | `evaluation/stats/dependence.py` | Reuse and extend | Add real clustered evidence, conservative-bound selection tests, and reference cases |
| `C-015` | Existing baseline contracts and runner | Adapt Hindsight's MIT reflection pattern as the `X-freeform` baseline | Keep provider-neutral interfaces, isolate reflection from the hot path, record cost and latency, and avoid importing Hindsight's storage or tenancy model |
| `UM-001` | Seeded generator, manifests, replay cache, split gate | Build the latent-user `own_U` generator | Add stable and evolving preferences, goals, constraints, decision policy, noise levels, change points, and oracle recovery |
| `UM-002` | Existing metric models and hand-computed test style | Reuse infrastructure and build UM definitions | Implement UM1–UM10, reference cases, time-point scoring, and correction-persistence scoring |
| `UM-003` | Existing baseline contracts, harness, replay and manifest support | Reuse the evaluation framework and build four behaviors | Implement `X-nomodel`, `X-static`, `X-asserted-only`, and `X-frozen` without changing Tier-A semantics |
| `C-016` | Existing judge validation, deterministic judge, and dev-only split discipline | Reuse workflow, author new data | Create the statement-quality calibration set, annotation protocol, and agreement report |
| `UM-016` | Existing seeded suite and rendering conventions | Build | Render each latent scenario in three paraphrased registers, Arabic, and code-switched form while preserving latent structure |
| `SD-009` | Existing admission, hierarchical-statistics, user-model metric, and baseline infrastructure | Reuse primitives and build calibration protocol | Measure stated-preference fast path, provisional versus verified trust, and realistic 3–10 observation sparsity |

## 3. Dependency order

```mermaid
flowchart TD
    PRE[W3.5 and G3.5 evidence] --> C010[C-010 artifact contract]
    PRE --> SD001[SD-001 metrics]
    PRE --> SD002[SD-002 admission]
    PRE --> SD008[SD-008 dependence]
    C010 --> C012[C-012 null suite]
    SD001 --> C012
    SD002 --> C012
    SD008 --> C012
    SD002 --> SD006[SD-006 ablation]
    SD001 --> SD007[SD-007 checker]
    SD002 --> SD007
    SD008 --> SD007
    SD003[SD-003 pooling] --> SD009[SD-009 sparsity]
    SD002 --> SD009
    UM001[UM-001 own_U] --> UM002[UM-002 metrics]
    UM001 --> UM003[UM-003 baselines]
    UM002 --> UM003
    C011[C-011 own_P] --> C016[C-016 calibration]
    UM001 --> UM016[UM-016 realism]
    C015[C-015 reflection baseline] --> C012
    C011 --> C012
    C012 --> G4[G4 and G4b]
    SD007 --> G4
    UM002 --> G4
    UM016 --> G4
    SD009 --> G4
```

Required order:

1. Confirm W3.5/G3.5 evidence and freeze W4 parameters from `V2-D30`, `V2-D31`, and `V2-D34`. **Completed for W4-A.**
2. Complete the reusable artifact, metrics, admission, and dependence foundations. **W4-A completed the artifact foundation.**
3. Complete `own_P` and `own_U` generators before any test split is used.
4. Build the real null suite against the public API, then complete the checker and calibration evidence.
5. Run G4 and G4b on development data only. No W5 implementation starts before both gates pass.

## 4. Proposed GitHub issue breakdown

The existing wave tracker remains the parent issue. When W4 implementation is authorised, promote these child issues from the tracker. The IDs below are planning labels, not GitHub issue numbers.

| Planned issue | Tasks | Title | Dependencies |
|---|---|---|---|
| `W4-A` | `C-010` | **Complete:** audit and complete the abstraction artifact and public stats contract | G3.5, existing `stats` wiring |
| `W4-B` | `SD-001`, `SD-002`, `SD-006` | Complete abstraction metrics, admission, and ablation controls | W4-A, existing stats modules |
| `W4-C` | `SD-003`, `SD-004`, `SD-005`, `SD-008` | Complete statistical validity and dependence instruments | W4-B, SciPy |
| `W4-D` | `SD-007` | Wire the statistics checker and CI evidence | W4-B, W4-C |
| `W4-E` | `C-011` | Build and freeze the generative-process suite | W4-A, harness and split gate |
| `W4-F` | `UM-001` | Build and freeze the latent-user suite | W4-A, harness and split gate |
| `W4-G` | `UM-002`, `UM-003` | Implement user-model metrics and personalization baselines | W4-F, W4-B |
| `W4-H` | `UM-016` | Add multilingual and paraphrased linguistic realism | W4-E, W4-F |
| `W4-I` | `C-015`, `C-016` | Add the reflection baseline and statement-quality calibration set | Existing harness, judge, W4-E |
| `W4-J` | `C-012` | Build the engine-driven null suite | W4-A, W4-B, W4-D, W4-E, W4-I |
| `W4-K` | `SD-009` | Calibrate sparse-user trust tiers and stated-preference handling | W4-C, W4-F, W4-G |
| `W4-L` | Gate | Demonstrate G4 and G4b and publish W4 evidence | W4-D, W4-G, W4-H, W4-J, W4-K |

Each promoted issue must include the task IDs, files owned, preserved invariants, acceptance criteria, tests, evidence paths, and a statement that confirmatory test splits and W5 runtime code are out of scope.

## 5. Acceptance and verification requirements

Every implementation issue must use the normal engine checks and preserve the independent engine environment. At minimum, W4 completion requires:

- `uv run --no-sync ruff check src tests research/benchmarks evaluation scripts`
- `uv run --no-sync ruff format --check src tests research/benchmarks evaluation scripts`
- `uv run --no-sync pyright`
- `uv run --no-sync python -m tests.engine_source_identity`
- `uv run --no-sync pytest -q -m 'not integration'`
- `python3 scripts/check_plan_refs.py`
- `python3 scripts/audit_status.py --check`
- `uv run --no-sync python scripts/plan_coverage.py --check`
- `uv run --no-sync python scripts/check_statistics.py`
- `uv run --no-sync python scripts/check_test_split_gate.py`

Database-backed null-suite tests must run through `Engine.call` under the restricted runtime role. They must verify tenant isolation, temporal `as_of` behavior, provenance visibility, channel separation, deletion closure, idempotency, and content-free audit behavior wherever the instrument exercises those paths.

The G4 evidence record must report scenario denominators, observed false admissions, `FAR_tau`, finite-sample upper bounds, seeds, split hashes, model identifiers, and the exact commit. G4b must include oracle recovery, hand-computed metric references, baseline failure signatures, and linguistic-register equivalence evidence.

## 6. Decisions recorded by this preparation

1. `UM-016` and `SD-009` are official W4 tasks. The 16-task count is superseded because it predates the approved `V2-D88` and `V2-D92` additions.
2. The current W4 total is 18 tasks and the roadmap total is 90 tasks. The three retired aliases remain aliases and are not counted as tasks.
3. Hindsight is used only as a clean-room baseline pattern for `C-015`. ChronaMind keeps its own storage, API, RLS, temporal model, deletion closure, channel routing, and cost accounting.
4. SciPy is used for appropriate probability and distribution primitives. It does not replace ChronaMind’s typed contracts, conservative dependence handling, or research-specific estimands.
5. `admission_calibration.py` remains a reusable calibration component and is explicitly excluded from the definition of `C-012`.
6. No external memory engine is adopted as a runtime dependency for W4.

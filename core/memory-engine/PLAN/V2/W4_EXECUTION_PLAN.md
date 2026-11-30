# W4 execution plan

**Status:** Implementation complete and gates evaluated. W4 implementation lanes are integrated through the main branch. G4 and G4b are recorded as failed in [`reports/w4/README.md`](../../reports/w4/README.md), so W5 remains blocked.

## Objective and boundaries

W4 delivers the measurement instruments required before W5 cognition work. It covers abstraction and user-model suites, metrics, statistical validity helpers, baselines, calibration evidence, and the G4/G4b gate records. It does not implement W5 cognition runtime, reflection scheduling, user-model inference, production personalization, or confirmatory test splits.

Every instrument must preserve the Memory Engine's public `Engine.call` boundary, tenant isolation, bitemporal semantics, provenance and deletion closure, channel integrity, content-free audit behavior, deterministic replay, and the statistical admission contract. Evaluation code remains provider-neutral and must not become a runtime dependency of the engine.

## Entry evidence

- G3.5 is met in `ROADMAP_V2.md` §6.1. The four relevance, multilingual, dense-recall, and quarantine criteria each have mutation-sensitive tests. The two structural criteria cover scope isolation and migration rollback fingerprints.
- W4 parameters are frozen by `V2-D30`, `V2-D31`, and `V2-D34`. The system thresholds are `tau_confidence = 0.90`, `tau_coverage = 0.60`, the hierarchical window is 90 days, and the dissent window is `K = 7` cycles.
- W4-A completed the schema-backed abstraction artifact and public `stats` contract. It exposes the three-state ledger, coverage, evidence generation, counter-search basis, refutation attempts, CP-bound confidence and method, verification metadata, expiry, derived staleness, and readable ids without content.

## Dependency order

```text
W4-A C-010
  ├── W4-B SD-001, SD-002, SD-006
  │     ├── W4-C SD-003, SD-004, SD-005, SD-008
  │     │     ├── W4-D SD-007
  │     │     └── W4-K SD-009
  │     └── W4-G UM-002, UM-003
  ├── W4-E C-011 ───────────────┐
  ├── W4-F UM-001 ── W4-G ──────┼── W4-H UM-016
  └── W4-I C-015, C-016 ────────┘
                                      └── W4-J C-012 ── W4-L G4/G4b
```

W4-C can start only after W4-B is reviewed. W4-G can start after W4-F and W4-B. W4-H requires both generators. W4-J requires W4-A, W4-B, W4-D, W4-E, and W4-I. W4-K requires W4-C, W4-F, and W4-G. W4-L is the final integration gate and is complete as an evidence decision. It records G4 and G4b honestly, including the remaining blockers.

## Task breakdown and ownership

| Lane | Tasks | Owned deliverables | Dependencies | Acceptance evidence |
|---|---|---|---|---|
| W4-A | C-010 | Artifact and `stats` contract | G3.5, existing wiring | public stats integration tests, content-free ids, ledger/verification/expiry/staleness fields |
| W4-B | SD-001, SD-002, SD-006 | Abstraction metrics, conservative admission helper, named ignore-undetermined positive control | W4-A | hand-computed references, 1,000+ ledger grid, evaluation/engine agreement to `1e-9`, ablation signatures |
| W4-C | SD-003, SD-004, SD-005, SD-008 | Hierarchical pooling, temporal/conformal procedures, always-valid looks, dependence correction | W4-B, SciPy | cold-start and posterior stability, block references, repeated-look coverage, conservative-bound selection |
| W4-D | SD-007 | Statistics checker and CI evidence | W4-B, W4-C | every `STATISTICS.md` table number, CP asset agreement within `1e-9`, named failure output, CI invocation |
| W4-E | C-011 | Seeded `own_P` generator, probes, oracle, manifest and frozen dev split | W4-A, harness | deterministic replay, latent rule recovery, no oracle leakage, split hash |
| W4-F | UM-001 | Seeded `own_U` generator, stable/evolving latent users, noise/change points, oracle and manifest | W4-A, harness | three noise levels, change-point recovery, latent secrecy, deterministic replay |
| W4-G | UM-002, UM-003 | UM1–UM10 metrics and four personalization baselines | W4-B, W4-F | hand-computed metric references, expected static/frozen failures, Tier-A semantic preservation |
| W4-H | UM-016 | Paraphrased, Arabic, and code-switched renderings | W4-E, W4-F | latent-equivalence checks across all registers, deterministic manifests, no semantic drift |
| W4-I | C-015, C-016 | Provider-neutral reflection baseline and dev-only statement-quality calibration | existing harness, W4-E | isolated reflection path, cost/latency accounting, annotation protocol and agreement report |
| W4-J | C-012 | Real null suite through public `infer` and `verify` | W4-A, B, D, E, I | no-pattern streams, scenario FAR, finite-sample bound, restricted-role and invariant checks |
| W4-K | SD-009 | Sparse-user calibration, stated-preference fast path, provisional/verified trust | W4-C, F, G | 3–10 observation calibration, honest provisional precision, verified threshold preservation |
| W4-L | G4, G4b | Final reports and gate evidence | D, G, H, J, K | G4 ≤5% floor with bound, G4b references/oracle/baseline/register evidence |

## Parallel execution policy

- Each independent implementation lane uses one Astra medium-effort T3 sub-agent and one isolated worktree.
- A lane owns only the files named in its brief. Shared plan files and runtime modules are changed by the parent during integration.
- The parent reviews each child commit, runs focused tests, and integrates one lane at a time after dependencies are satisfied.
- No child starts a dependent lane. The parent starts the next layer only after the prior lane's tests, diff, and architecture review pass.
- Review-only agents may inspect integrated changes, but they do not edit the implementation worktree.
- Any conflict, scope expansion, or statistical definition change pauses integration until the parent reconciles it against the canonical V2 documents.

## Verification gates

Each implementation lane must pass its focused tests and the engine static gates. After each integration layer, run:

```bash
uv run --no-sync ruff check src tests research/benchmarks evaluation scripts
uv run --no-sync ruff format --check src tests research/benchmarks evaluation scripts
uv run --no-sync pyright
uv run --no-sync python -m tests.engine_source_identity
python3 scripts/check_plan_refs.py
python3 scripts/audit_status.py --check
uv run --no-sync python scripts/plan_coverage.py --check
uv run --no-sync python scripts/check_statistics.py
uv run --no-sync python scripts/check_test_split_gate.py
uv run --no-sync pytest -q -m 'not integration'
```

With disposable PostgreSQL available, run the full suite through `Engine.call`, including RLS, temporal, provenance, channels, deletion, idempotency, and audit assertions:

```bash
uv run --no-sync pytest -q
```

## Final W4 acceptance

- G4's real null suite drives `infer` and `verify` over no-pattern streams and reports scenario denominators, false admissions, `FAR_tau`, finite-sample upper bounds, seeds, split hashes, model identifiers, and the exact commit.
- G4b includes oracle recovery, hand-computed metric references, expected failure signatures for `X-static` and `X-frozen`, and linguistic-register equivalence evidence.
- All implementation lanes are complete. G4 fails because every stored null candidate is false, yielding candidate-level `FAR_tau = 1.0` with a 1.0 upper bound. G4b fails independent own_U oracle recovery because the current generator's sealed metadata is not reconstructible from public events. These blockers are documented in [`reports/w4/README.md`](../../reports/w4/README.md). No W5 runtime work is included.
- The final branch passes the complete local and remote-facing static, API, Studio, and engine checks. The parent reviews the complete diff and history, pushes without force, and opens a PR that remains unmerged for review.

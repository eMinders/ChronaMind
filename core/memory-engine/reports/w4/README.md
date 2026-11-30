# W4 development gate record

**G4 PASS. G4b PASS. W4 acceptance criteria are satisfied.** The decision criteria are in [Roadmap §7](../../PLAN/V2/ROADMAP_V2.md) and the [W4 implementation plan](../../PLAN/V2/W4_IMPLEMENTATION_PLAN.md). The final replay was measured from clean commit `2cdd0b7fa7b463430a6de6a1596e6e41e99d5978` and the evidence record was committed in `d917750`. Only development streams were generated or scored.

## G4 · Public-engine null suite

The [raw record](g4_dev.json) contains one row per scenario, public operation outcomes, and the distribution of the engine's recorded confidence bounds. The [replay](replay_g4.py) provisions a fresh principal for each scenario and selects the private user-root scope explicitly. It calls the unmodified C-012 runner against `wire_engine` and the restricted database role. The runner generates candidate statements deterministically. The embedder and relevance judge are both disabled. No provider model participated.

| Quantity | Development result |
| --- | ---: |
| Independent scenario streams / registered methods (calls) | 100 / 100 |
| Episodes, support and held out per scenario | 36, 24 and 12 |
| Public `infer` calls / stored candidates | 100 / 100 |
| Public `verify` calls / successful verifications | 100 / 0 |
| Foreign-principal reads refused / attempted | 100 / 100 |
| C-012 scenarios with a threshold-qualified false admission / scenarios | 0 / 100, CP upper 0.03621669 |
| C-012 `far_tau`, false threshold-qualified candidates / threshold-qualified candidates | 0 / 0, undefined |
| C-012 scenario and candidate CP upper bounds | 0.03621669 and undefined for 0 candidates |
| Audited `confidence_lower` / threshold, all 100 assessments | 0.857526 / 0.900000 |
| Scenarios with a threshold-qualified false admission / scenarios | 0 / 100, CP upper 0.03621669 |
| False threshold-qualified candidates / threshold-qualified candidates | 0 / 0, FAR and CP bound undefined |

CP uses the upper end of the equal-tailed 95% Clopper–Pearson interval (one-sided 97.5%). The roadmap specifies an admission at `confidence_lower ≥ τ`. `infer` creates a provisional hypothesis and is reported separately. A false admission is counted only when `verify` successfully crosses the thresholded statistical gate. All 100 verification calls returned `precondition_failed/admission_bound_unmet`, so the threshold-qualified scenario rate is 0/100 with a 3.62% upper bound. The archived JSON encoded the empty candidate denominator as `far_tau: 0.0`. The report reader now returns `null` for that historical value. Both the candidate-conditioned rate and its interval are undefined.

The development seed is `20261212`. C-012 keys each stream with `C-012/20261212/{index}` for indices 1–100. The frozen input digest is `b79fcac108c1a634df2a4b9e7afe166d0cfd41ed5e9004d304bbc72a38d39632`; the separate own_P split digest used as the method parameter hash is `aacfa2e43c94213b334ee66a8e4ee1c2a1c843a4a87392138356952bf84fe22b`. The original clean measured checkout was `222e0b6d3a58cf19a31513a4f7565c94c02fe7b1`. The corrected evidence source and frozen own_U artifacts are recorded by the commits that follow in this branch. The initial root-scope caller could not read the nested private sources. That diagnostic produced zero soundness assessments and was excluded. SD-007's numerical checker passed, including rejection of `(5, 0, 45)` with lower confidence 0.0333 and coverage 0.10.

## G4b · Instrument evidence

| Criterion | Observed result and scope |
| --- | --- |
| UM-001 oracle recovery | **Pass.** `recover_latent_user` reconstructs stable preferences, the visible preference change, goals, constraints, decision policy, and change point from `public_events()` only. Across all 20 dev users, changing sealed metadata with byte-identical public events leaves the recovered answer unchanged. |
| UM-002 hand references | **Pass for the scored references.** UM1–UM8 matched `0.7, 2, 1, 1/3, 0.5, 0.5, 0.5, 0.5`. The supplementary UM9 case misses the first post-switch preference and recovers the second (mean F1 `0.5`). UM10's two decisions yield prefix points `(0,0), (1,1), (1,0.5)` for interventions and utility. UM9 here exercises the implementation's preference-F1 component. |
| X-static and X-frozen | **Pass for the expected failure signature.** On the evolving third dev scenario (seed 17), each baseline kept its first value. Each had no detected revision (UM2 `None`) and missed all three post-change probes (UM3 `0/3`). Both controls implement the same first-value rule in this revision. |
| UM-016 register equivalence | **Pass for the scored evidence.** An evidence-side decoder reads weather, shift and route from each rendered own_P utterance and the recovered rule matches in 100/100 variants (20 per register). For own_U the structural checks pass for 100/100 variants, preserving IDs, temporal order, context, action and explicit-facet labels. The public-event own_U solver is independent of the sealed envelope. |
| SD-009 sparse calibration | **Fixture reproduced.** Behavioural cases with 3, 5 and 7 daily observations remain provisional (lower bounds 0.734712, 0.834518 and 0.879821). The 10-day case aggregates 97 supports and 3 counters, giving lower bound 0.914824 and verified status. The stated single-valued fixture uses the assertion fast path. The reported provisional precision is a pooled posterior mean on fixed counts; this fixture supplies no held-out empirical precision estimate. [Calibration record](../calibration/sd009_sparse_user.md) |

The [register manifest](../../research/benchmarks/renderings/MANIFEST.txt) records both source split hashes and rendered payload hashes (own_P seed `101101`, own_U seed `102402`). The own_U public-event solver recovers preferences, change point, goals, deadlines, and constraints from event content. It does not read the sealed latent envelope. The [additional checks](check_g4b.py) reproduce the oracle substitution control, own_P register decoding and UM9/UM10 references.

## Reproduction

From `core/memory-engine`, run `uv sync --frozen`. Use the disposable PostgreSQL service from the engine compose file. The commands below use its default local-only test credentials and an isolated project and port. To reproduce the original G4 provenance fields, run the replay from a clean checkout at the measured SHA and write its output outside the checkout. Later revisions record their own commit and dirty state.

```sh
export CME_TEST_DB_PORT=55434
docker compose -p cme-w4l up -d --wait
export CME_TEST_DATABASE_URL=postgresql://cme_test:cme_disposable_local_only@127.0.0.1:55434/cme_compatibility
uv run --no-sync python -m reports.w4.replay_g4 /tmp/g4_dev.json
docker compose -p cme-w4l down -v
```

On the evidence revision, run the development-only instrument and report checks.

```sh
uv run --no-sync python scripts/check_statistics.py
uv run --no-sync python -m reports.w4.check_g4b
uv run --no-sync pytest -q tests/test_w4_gate_report.py evaluation/baselines/tests/test_user_model.py \
  evaluation/stats/tests/test_sparse_calibration.py research/benchmarks/tests/test_renderings.py \
  research/benchmarks/tests/test_own_p.py::test_oracle_recovers_rule_and_probe_answers_from_only_public_turns
```

## Integrated implementation history

| Area | Integrated commits |
| --- | --- |
| Abstraction contract, proposal metrics, controls, pooling and inference | `08fdcf7`, `b0ea64d`, `140aa9c` |
| SD-007 numerical validation | `01923e5` |
| own_P, own_U, split reconciliation and linguistic renderings | `b331a3f`, `25066cf`, `46032c9`, `378da99` |
| Statement calibration and X-freeform | `1d11ae6`, `34f1ae4` |
| UM metrics and deterministic baseline controls | `a5a905e` |
| C-012 public runner and integration typing | `e86ffe2`, `540792d` |
| SD-009 sparse calibration | `a105d84` |

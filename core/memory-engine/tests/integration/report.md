# Pre-W5 J7 testing-matrix evidence report

**Status:** Technical evidence assembled. J7 is not signed. No confirmatory split was read.

## Scope

This report maps the pre-W5 technical evidence required before the development pilot. It records executable repository evidence and preserves the distinction between an automated pass and the required human sign-off.

## Executed evidence

| Area | Evidence | Result |
|---|---|---|
| Full migrated schema | `tests/integration/` suite against PostgreSQL 16 / pgvector 0.8.7 | Passed in the final W4 verification, 5,079 passed and 21 skipped |
| Replay clock and queue | `test_replay_gate_db.py`, `test_clock_queue_db.py` | Included in the final engine verification |
| Slow-lane concurrency and lease fencing | `test_slow_lane_concurrency_db.py` | 10 focused tests passed with the pinned disposable database |
| Database and pgvector compatibility | `tests/test_database_compatibility.py` | 5 focused tests passed with the pinned disposable database |
| RL-093 mandatory LOAD-CONC | `test_slow_lane_concurrency_db.py::test_eight_slow_lane_workers_commit_one_temporal_claim_per_turn` | Passed. Four workers per user claimed eight distinct jobs under the runtime role. A deliberately overlapping claim hit `no_bitemporal_overlap` and rolled back the first attempt. Retry produced the eighth committed claim. Each turn had one evidence-linked claim after duplicate enqueue and completion replay. |
| RL-093 synthetic write study | `test_concurrency_and_hnsw.py::test_eight_workers_complete_bitemporal_writes_without_duplicates_or_deadlocks` | Passed, 8 independent connections and 4,000 synthetic rows. A local pinned-database run observed worker P50/P95 of 1731.187/1733.417 ms, and each run prints its measured values. |
| RL-093 HNSW comparison | `test_concurrency_and_hnsw.py::test_hnsw_recall_is_compared_with_exact_scan` | Passed, eight deterministic queries, minimum recall threshold 0.90, HNSW plan asserted |
| RL-093 scale qualification | Synthetic study is a concurrency and index-path regression check | It does not establish production throughput or high-scale ANN quality. The 4,000-row fixture and eight queries are deliberately reported as development evidence only. |
| Frozen split integrity | `scripts/check_test_split_gate.py` | Passed, all nine frozen split files covered |
| Statistical formulas | `scripts/check_statistics.py` | Passed |
| Plan references and ownership | `scripts/check_plan_refs.py PLAN/V2`, `scripts/plan_coverage.py --check` | Passed |
| Non-integration regression | `uv run pytest -q -m 'not integration'` | 3,479 passed, 18 skipped |

The mandatory LOAD-CONC test calls `claim_one`, `complete_one`, and `apply_extraction` on the migrated tables. The separate timing and recall study uses independent connections and an isolated synthetic table. It never loads benchmark data, frozen scenario content, or confirmatory artifacts. Its worker timing and recall observations are development infrastructure evidence. The timing values are host-dependent and are recorded as an observed development run, not as a portable performance claim. They do not establish production throughput, high-scale ANN quality, or research outcomes.

## J7 rows still requiring review

The repository contains the named test and evidence for the mandatory rows carried into V2. A human J7 review must verify the complete row-by-row matrix, inspect any environment-gated integration skips, and sign the gate record. Automated CI status does not impersonate that sign-off.

- `RL-090` archival T1–T5 evidence is present and covered by the final engine verification.
- `RL-091` invariant declarations and enforcement tests are present.
- `RL-092` replay and queue clause map is present and tested.
- `RL-093` has development evidence for slow-lane contention and a separate descriptive HNSW comparison.
- `RL-094` remains unsigned pending the required methodology and engineering review.

## Explicit non-claims

This report does not claim J7 or J8 approval. It does not freeze `D-09`–`D-14`, `D-21`, or `D-22`. It does not authorize `own_P` test access. It does not create a `PilotFreeze` envelope or one-shot claim.

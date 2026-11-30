# PDP-1 provider-free development protocol

## Decision

PDP-1 replaces the unavailable provider-backed portions of the pre-W5 development package with a bounded synthetic calibration protocol. It is authorized by the Project Owner's instruction for this recovery task and is recorded as an internal project decision. It does not authorize W5 implementation, protected-data access, or confirmatory evaluation.

## Scientific purpose

The original J8 parameters serve two purposes. They exercise deterministic selection rules and estimate development-only budgets and variability before a confirmatory study. PDP-1 preserves the first purpose and supplies development-only local estimates for the second within a synthetic domain. It does not estimate performance on LongMemEval, LoCoMo, Graphiti, or any external provider.

## Inputs and execution

- Fifty generated rows from `evaluation/pilot/replacement_measurement.py`.
- Fixed seed `42`.
- No repository benchmark cache is opened.
- No provider, model, tokenizer, network, database, Graphiti service or held-out split is used.
- Paired outputs for P, A2, B0, A3, a local graph index, and local history replay are emitted and hashed.
- Token counts are computed from generated records and the fixed local accounting rule.

Run the protocol with

```sh
uv run python -m evaluation.pilot.replacement_measurement \
  --output evaluation/pilot/pdp1_measurements.json
```

The committed output is reproducible with seed 42. The test suite checks deterministic replay, complete D-09 through D-14/D-21/D-22 coverage, paired-output cardinality, and seed sensitivity.

## Measurement interpretation

| Decision | PDP-1 result | Interpretation |
|---|---:|---|
| D-09 | `B_mem = 2048` | Local synthetic context-fit rule selected the budget. |
| D-10 | `k = 10` | Local synthetic ranking selected the primary retrieval depth under the explicit k-dependent fit rule. |
| D-11 | `delta_pres = 0.0257` | Local paired present-state calibration result. |
| D-12 | `delta_luar = 0.0300` | Local paired update calibration result with ASR reduction `0.4242`. |
| D-13 | passed at `N=50` | Explicit synthetic control fields produce zero leaks, zero never-stated false positives, and A8 share 1.0. |
| D-14 | `T=50`, `G=50` | Local variability-based design floor. |
| D-21 | excluded | Graphiti is replaced by a local graph fixture with whitespace-delimited token accounting for engineering cost accounting. |
| D-22 | 400 projected histories | Local history replay projection, not LongMemEval coverage. |

## Non-claims and governance

PDP-1 results are genuine synthetic development measurements. They cannot be used to claim registered RL-100 values, LongMemEval recall, Graphiti inclusion, provider cost, own_P eligibility, G5, G5b, or a confirmatory result. The original `own_P` split is quarantined under #343. A future confirmatory study requires a separately authorized protocol and its own eligibility decision.

Because PDP-1 never authorizes a confirmatory run, a signed three-role `PilotFreeze` is unnecessary for this development-only scope. The existing signed-freeze guard remains unchanged and continues to require all three roles for any future test-split run. This governance decision removes a dependency from PDP-1 while preserving the stronger gate for confirmatory work.

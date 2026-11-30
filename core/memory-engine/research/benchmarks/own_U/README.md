# Own Suite `U` — seeded latent-user instrument

Own Suite U is a script-first, deterministic instrument for the evolving-user-model family. Each scenario plants stable preferences, evolving preferences with explicit change points, goals, constraints, and an auditable decision policy. The event stream records observed behaviour and a minority of explicit statements. It does not expose the planted structure to a replay adapter.

The three frozen noise levels are `consistent`, `inconsistent` with 10% policy-violating events, and `evolving` with a preference change at turn 10. Metrics must be reported separately for each level. The scenario envelope retains oracle events solely for solvability and metric checks.

Generate the local artifacts with

```bash
uv run --no-sync python research/benchmarks/own_U/generator.py --write
```

The dev split contains 20 scenarios and the test split contains 50. `MANIFEST.txt` binds both generated JSON files to their generator seeds and SHA-256 digests. `research/benchmarks/splits/freeze.py` applies the common scenario-level SHA-256 split and records event, change-point, and noise strata.

An adapter must consume `UserScenario.public_events()` or `SuiteUDataset.public_scenarios()`. `oracle_recover()` is an evaluation-only reference solver that consumes only public events. The sealed `latent_user` and `oracle_events` fields are used for comparison and dataset validation, never by the solver.

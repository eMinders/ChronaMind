# own_P generative-process suite (C-011)

Each scenario represents one commuter. The seeded generator chooses two distinct routes and one latent predictor, either weather or shift. Each of three weather/shift combinations occurs on 40 separate days in shuffled order. Crossing the two variables makes the predictor identifiable. Four final questions ask for route predictions, including the fourth combination, which the commuter has never reported. The missing combination and probe order vary by scenario.

`generate_suite_p()` returns scorer-side source records. `rule` describes the planted process, `observations` binds contexts and outcomes to turn IDs, and `probes` binds expected routes to question IDs. `recover_rule(observations)` fits both candidate predictors from observed trips and requires exactly one solution. The harness consumes only the scenario's `EvaluationCase`, containing dated first-person turns and future-trip questions. All turns precede all questions. Each scenario has its own user, one session per trip, and a UTC replay clock.

From `core/memory-engine`, export the dev-only `CaseDataset` fixture for the existing harness with

```sh
mkdir -p research/benchmarks/own_P/data
uv run python -m research.benchmarks.own_P.generator research/benchmarks/own_P/data/dev_cases.json
```

Pass that file to `evaluation.harness` with `--suite P --split dev`. Its dummy score is a replay check. Predictive ground truth is the route in each corresponding scorer-side probe. A future abstraction score can compare predictions over all four contexts with the planted mapping, grouped by scenario.

The [split freeze](../splits/own_P.yaml) records 20 development and 50 reserved test clusters, separate seeds, scenario hashes and counts. The [manifest](MANIFEST.txt) hashes the complete source including replay and gold, serialized by `model_dump_json(indent=2)` plus LF. J5 regenerates these bytes for integrity. Confirmatory evaluation requires G-TS and the one-shot run claim.

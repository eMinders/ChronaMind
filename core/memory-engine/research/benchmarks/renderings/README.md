# Linguistic renderings for UM-016

UM-016 is a deterministic, provider-free rendering layer over the frozen development scenarios in own_P and own_U. It emits five variants for every source scenario.

- `conversational`, `formal`, and `concise` are paraphrased English registers.
- `arabic` uses Arabic connective language while retaining the generated labels.
- `code_switched` mixes Arabic connective language with the generated labels and English action wording.

`render_p_scenario()` and `render_u_scenario()` copy the source event records and replace only user-facing content. Scenario ids, user ids, event ids, labels, event kinds, timestamps, ordering, and own_P probe cardinality remain unchanged. The returned envelopes carry a SHA-256 digest of the complete source scenario for replay auditing. They do not expose the own_P rule or the own_U latent user to an adapter.

The manifests bind the canonical JSON digest of each rendered dev stream to its source generator seed and frozen split hash. Regenerate and verify them with

```bash
uv run --no-sync python -m research.benchmarks.renderings.manifest --write
uv run --no-sync python -m research.benchmarks.renderings.manifest --check
```

These fixtures are development-only. The existing own_P and own_U test splits remain locked and are not rendered for confirmatory evaluation.

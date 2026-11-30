# Issue #343 protected-split disposition

## Scope and handling boundary

This record audits the protected split contract, the authorization design, and the public own_P manifests. It does not access, regenerate, inspect, execute, or score protected held-out data. The reviewed identity records are the public `research/benchmarks/splits/own_P.yaml`, `research/benchmarks/own_P/MANIFEST.txt`, `research/benchmarks/splits/FREEZE_LIST.md`, the guard and split-gate sources, and the issue-related repository commits.

A project-owner-delegated internal methodological decision is recorded below. It is not independent external review and does not claim the split was untouched.

## Facts that can be decided mechanically

- The frozen own_P contract identifies `scenario_id` as the cluster key, records separate generator seeds `101101` for development and `201101` for test, and records 20 development and 50 test clusters.
- The own_P manifest records digests for `own_P_dev.json` and `own_P_test.json`. These are identity bindings only. They do not establish who accessed either source or whether a prior access was scientifically eligible.
- The freeze list records the own_P split payload and split-file digests and states that confirmatory access requires G-TS.
- The intended G-TS design combines frozen-split integrity, suite coverage, a signed `PilotFreeze`, and a durable one-shot claim before confirmatory dispatch. The guard validates three distinct roles, binds the freeze envelope and freeze list to a git tag, and rejects placeholder or duplicate signatories.
- A successful integrity check would establish consistency of the recorded public identities. It would not establish historical non-access, restore eligibility after an exposure, or constitute a human sign-off.

## Branch-state finding

The consolidated checkout includes the #343 guard corrections. `authorize_confirmatory_run` performs suite-scoped integrity validation, and the durable one-shot claim is persisted before the selected test split is read. Regression coverage exercises unrelated-suite isolation, aliases, and interrupted first reads.

These controls repair the authorization ordering and scope defects. They do not establish historical eligibility after the prior manifest access and split-regeneration exposure. Current file integrity is a mechanical property and cannot restore that eligibility.

## Own_P eligibility disposition

**Disposition under delegated Project Owner authority:** quarantine and retire the existing split from future confirmatory use.

The recorded manifest access and split-regeneration exposure prevent a defensible claim of historical eligibility. Current byte integrity cannot reverse that history. The existing split remains preserved for audit, but no one-shot claim or confirmatory result may use it under the current protocol. A future confirmatory study requires a fresh prospective replacement protocol with a new generation and access ledger.

The corrected guard behavior remains mandatory for any future protected run. PDP-1 does not read or regenerate the quarantined split.

## Future authorization requirements

1. A new confirmatory protocol must define a fresh prospective replacement split and access ledger.
2. Any future protected test-split run still requires the existing signed `PilotFreeze` roles and durable one-shot claim.
3. No confirmatory own_P claim, result, or scientific conclusion may use the quarantined split.

## Review provenance

- Issue-specific correction record: commit `6cc179ae360ac2b4fd83f9741cd342bd39d9e9a7`, subject `fix(prew5): scope confirmatory integrity to the claimed suite (Refs #343)`.
- Current branch review basis: `core/memory-engine/evaluation/harness/guard.py`, `core/memory-engine/evaluation/harness/split_gate.py`, `core/memory-engine/research/benchmarks/splits/own_P.yaml`, `core/memory-engine/research/benchmarks/own_P/MANIFEST.txt`, and `core/memory-engine/research/benchmarks/splits/FREEZE_LIST.md`.
- This document is a technical disposition package. It carries no signature, authorization, or approval.

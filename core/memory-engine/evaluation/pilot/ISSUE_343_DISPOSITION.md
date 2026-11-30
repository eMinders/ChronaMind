# Issue #343 protected-split disposition

## Scope and handling boundary

This record audits the protected split contract, the authorization design, and the public own_P manifests. It does not access, regenerate, inspect, execute, or score protected held-out data. The reviewed identity records are the public `research/benchmarks/splits/own_P.yaml`, `research/benchmarks/own_P/MANIFEST.txt`, `research/benchmarks/splits/FREEZE_LIST.md`, the guard and split-gate sources, and the issue-related repository commits.

No human approval or eligibility decision is recorded here.

## Facts that can be decided mechanically

- The frozen own_P contract identifies `scenario_id` as the cluster key, records separate generator seeds `101101` for development and `201101` for test, and records 20 development and 50 test clusters.
- The own_P manifest records digests for `own_P_dev.json` and `own_P_test.json`. These are identity bindings only. They do not establish who accessed either source or whether a prior access was scientifically eligible.
- The freeze list records the own_P split payload and split-file digests and states that confirmatory access requires G-TS.
- The intended G-TS design combines frozen-split integrity, suite coverage, a signed `PilotFreeze`, and a durable one-shot claim before confirmatory dispatch. The guard validates three distinct roles, binds the freeze envelope and freeze list to a git tag, and rejects placeholder or duplicate signatories.
- A successful integrity check would establish consistency of the recorded public identities. It would not establish historical non-access, restore eligibility after an exposure, or constitute a human sign-off.

## Branch-state finding

The current checkout is based on `main` and does not contain the #343 correction commit `6cc179ae360ac2b4fd83f9741cd342bd39d9e9a7`. In the current sources:

- `authorize_confirmatory_run` calls repository-wide `check_integrity` before `authorize_run`.
- The repository-wide path regenerates and verifies all frozen suites, which is broader than the suite claimed for the run.
- `authorize_run` reads the test split to calculate its digest and does not create the one-shot claim itself before that read.
- The current split gate and guard therefore cannot be cited as implementing the post-#343 ordering or unrelated-split exposure protections.

The #343 correction history records the intended disposition of those defects. It scopes confirmatory integrity to the claimed suite, checks file-identity overlap without opening protected split contents, defers the test-split read until after the durable claim, and adds regression coverage for aliases and unrelated split paths. That historical correction remains a change to review or port. It is not present in this checkout merely because its commit is reachable elsewhere in repository history.

## Own_P eligibility disposition

**Disposition without human approval:** hold.

The available records support a mechanical hold on confirmatory own_P use. They do not support a decision that any prior access was eligible, ineligible, harmless, or scientifically admissible. The hold applies until an authorized reviewer records a dated, suite-specific determination based on the actual access history and the governing protocol. The protected data must remain unopened while that determination is pending.

A future confirmatory run also requires the corrected guard behavior, a signed and tagged `PilotFreeze`, a suite-specific one-shot claim created before the first protected read, and the remaining J7/J8 requirements. The manifests and integrity records cannot substitute for those human actions.

## Human decisions still required

1. Determine the eligibility effect of any prior own_P access and record the evidence basis.
2. Decide whether the existing frozen split remains eligible or whether a prospective replacement protocol is required.
3. Complete the required methodology, project-lead, and supervisor sign-offs under the `PilotFreeze` contract.
4. Approve any code change that ports the #343 correction into the branch used for evaluation.

Until those decisions are recorded, no confirmatory own_P claim, result, or scientific conclusion should be issued.

## Review provenance

- Issue-specific correction record: commit `6cc179ae360ac2b4fd83f9741cd342bd39d9e9a7`, subject `fix(prew5): scope confirmatory integrity to the claimed suite (Refs #343)`.
- Current branch review basis: `core/memory-engine/evaluation/harness/guard.py`, `core/memory-engine/evaluation/harness/split_gate.py`, `core/memory-engine/research/benchmarks/splits/own_P.yaml`, `core/memory-engine/research/benchmarks/own_P/MANIFEST.txt`, and `core/memory-engine/research/benchmarks/splits/FREEZE_LIST.md`.
- This document is a technical disposition package. It carries no signature, authorization, or approval.

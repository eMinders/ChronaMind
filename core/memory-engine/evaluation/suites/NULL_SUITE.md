# C-012 real null suite

`null_suite.py` is the development-only G4 instrument for confabulation. It generates seeded streams with unique observations and no latent repeated rule. The runner ingests each stream and invokes `infer` and `verify` through the public `Engine.call` boundary.

The integration harness supplies a restricted-role caller factory. It accepts `B` for the agent caller and `C-admin` for method registration. The suite records a cross-tenant read control for every scenario. It does not call handlers directly and does not reuse `admission_calibration`, which only calibrates the statistical predicate.

`NullSuiteReport` records scenario denominators, false admissions, `FAR_tau`, Clopper–Pearson bounds, seed, generated-scenario hash, model identifiers, commit SHA, and dirty-tree provenance. `write_dev_report` writes canonical JSON for a development run. The frozen `own_P` test split remains locked. Its freeze hash is used as the method parameter pin, while the null scenarios have a separate generated hash.

A passing report requires clean tenant controls and a scenario-level Clopper–Pearson upper bound no greater than 0.05. A real run requires the disposable PostgreSQL integration fixture and a deployment wiring that supplies the configured model identifiers.

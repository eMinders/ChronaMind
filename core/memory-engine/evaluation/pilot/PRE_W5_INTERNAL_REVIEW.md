# Pre-W5 internal technical and methodological review

**Review type:** Project-owner-delegated internal self-review
**Review head:** `73764ee5245bb32196e9be268f2c1e0ecfc0f5e7`
**Scope:** J7 engineering evidence, J8 preparation, split guards, migration 035, CI, and repository integration
**Status:** Technical review complete. Research authorization gates remain explicit.

This record is an internal review. It does not represent independent third-party review, an external signature, a signed PilotFreeze, or eligibility restoration for `own_P`.

## Review passes

### Architecture and API boundary

The engine remains provider-free. Provider and baseline implementations stay in evaluation integrations. The public `Engine.call` boundary, tenant principal binding, and role checks remain covered by the existing API and integration tests. No W5 runtime files were changed in this closure pass.

**Finding:** no actionable architecture defect in the reviewed Pre-W5 changes.

### Security and tenant isolation

The agent memory path and inspector path retain separate tokens and principals. The inspector principal is derived from the authenticated user. Boundary tests cover provider imports and prohibited dependencies. The reviewed changes do not broaden authority or add a request-controlled principal.

**Finding:** no actionable security defect in the reviewed Pre-W5 changes.

### Database integrity, provenance, and deletion

Migration 035 rejects ordinary archived rows without provenance while preserving the legal `source_deleted` tombstone transition. Forward and rollback SQL are present. PostgreSQL regression coverage exercises rejection and valid deletion-tombstone acceptance. Existing deletion and RLS suites remain in the applicable verification set.

**Finding:** the NULL-sensitive archived-provenance defect is repaired and covered.

### Temporal and channel invariants

The reviewed changes preserve bitemporal validation, content-free audit behavior, and channel separation. The selected engine integration set passed, and the broader local non-integration suite passed. No content or protected benchmark value was added to logs or evidence.

**Finding:** no actionable invariant defect found in the reviewed scope.

### Concurrency and transactional behavior

The LOAD-CONC evidence covers eight slow-path workers across two users, same-user contention, rollback, retry recovery, and replay idempotency. The database integration tests passed. The synthetic RL-093 HNSW study remains descriptive and is not used as a substitute for LOAD-CONC.

**Finding:** the previously identified mandatory slow-path evidence gap is closed technically.

### Evaluation guards and benchmark integrity

The durable one-shot claim is created before the selected-suite protected read. Integrity checks are scoped to the claimed suite. The single-configuration runner refuses an unpaired `own_P` confirmatory invocation. Zero-candidate FAR remains undefined. Null-suite evidence validation fails closed.

Issue #343 records prior manifest access and split-regeneration exposure. These records prevent a claim that historical eligibility was preserved. The current disposition is a methodological hold pending the documented eligibility decision.

**Finding:** guard-ordering and scope defects are repaired. Historical eligibility remains a governance decision and is not inferred from current file integrity.

### Statistical validity

The reviewed code preserves candidate-conditioned FAR undefinedness at a zero denominator, Holm family accounting, CP-bound admission inputs, and selector validation. Synthetic selector replay verifies wiring only. It cannot determine registered pilot values without the required development observations and metering.

**Finding:** no statistical implementation defect found in the reviewed selector and reporting changes. Registered D-09, D-10, D-11, D-12, D-14, D-21, and D-22 values remain unfrozen.

### CI and reproducibility

Repository, API, Studio, engine static, synthetic, and selected PostgreSQL checks pass locally. The full custom-engine workflow includes G-TS and repository-data checks. Those checks are unsuitable for the restricted pre-W5 verification path because they inspect or regenerate protected split material. They must not be described as executed by this review.

**Finding:** safe local verification is reproducible. Protected-data workflow execution remains intentionally withheld.

## J8 evidence classification

The committed `engineering_smoke.json` and selector tests are genuine deterministic synthetic engineering evidence. They establish selector wiring, serialization, hash recording, and fail-closed arithmetic. They do not establish registered pilot measurements, provider-backed cost, Graphiti inclusion, paired system outputs, or LongMemEval development results.

The repository contains no provider credentials, no Graphiti service, and no separately authenticated LongMemEval development export available to this review. The cached LongMemEval source is a mixed source that the adapter hashes and parses before filtering. It is excluded from this review.

## Decisions recorded under delegated authority

1. Keep W5 runtime implementation untouched.
2. Keep `own_P` confirmatory eligibility on hold because prior exposure history cannot be resolved mechanically.
3. Treat the synthetic pilot package as engineering evidence only.
4. Do not create a PilotFreeze, signatures, one-shot claim, confirmatory result, or replacement claim from unavailable evidence.
5. Keep the registered J8 parameters unfrozen until an admissible development source and provider-backed measurements exist.

## Completion assessment

The Pre-W5 engineering preparation and internal self-review are complete for the locally admissible scope. Full Pre-W5 governance closure is not established by this record because the registered J8 evidence, historical `own_P` eligibility decision, and protected-data authorization prerequisites are absent.

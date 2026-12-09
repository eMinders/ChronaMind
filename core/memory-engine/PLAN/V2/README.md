# ChronaMind Memory Engine — Planning & Specification Index

ChronaMind's memory engine is a general-purpose, bi-temporal cognitive memory substrate (Tier A) paired with an unprivileged cognition and evolving user-model layer (Tier B) accessed exclusively through the public API, plus domain profiles configured as data (Tier C).

## Live Status (Derived Automatically)

Do not manually duplicate implementation status, API counts, migration numbers, or module maps in markdown. Inspect live status directly from code and tests:

```bash
cd core/memory-engine
uv run --no-sync python scripts/plan_status.py          # live summary from contract, migrations, and ledger
uv run --no-sync python scripts/plan_status.py --check  # validate links, contract sync, and contributor-neutrality
```

## Authority Order

When documents and code are read together, precedence is:

1. **Executable contracts & tests** (`src/custom_memory_engine/api/contract.py`, `src/custom_memory_engine/schema/migrate.py`, `tests/`) — ground truth for shipped behavior.
2. **[`ARCHITECTURE_V2.md`](ARCHITECTURE_V2.md)** — core architecture: orthogonal axes, artifacts, admission policies, scope isolation, channels, staged retrieval, deletion ordering, and invariants (`I1′`–`I17`).
3. **[`DECISIONS_V2.md`](DECISIONS_V2.md)** — binding architectural decisions (`V2-D01`–`V2-D144`).
4. **[`API_V2.md`](API_V2.md)** — public API contract (operations, tier matrix, signatures, error codes; checked mechanically against `api/contract.py` by `tests/test_api_contract.py`).
5. **[`INVARIANT_LEDGER.md`](INVARIANT_LEDGER.md)** — enforcement sites and regression tests for every declared invariant (checked mechanically by `tests/test_invariants_declared_and_enforced.py`).
6. **Domain specifications:**
   - **[`CHARTER.md`](CHARTER.md)** — project identity, three-tier separation, non-goals, and constraining principles.
   - **[`CHANNELS.md`](CHANNELS.md)** — four-channel output contract (`facts`, `hypotheses`, `procedures`, `conflicts`) and rendering invariants.
   - **[`DELETION_ORDER.md`](DELETION_ORDER.md)** — two-phase deletion closure ordering and 12-channel leak verification.
   - **[`STATISTICS.md`](STATISTICS.md)** — finite-sample inference verification methodology (Clopper–Pearson, dependence bounds, partial identification; verified by `scripts/check_statistics.py`).
   - **[`USER_MODEL.md`](USER_MODEL.md)** — evolving user model structure, lifecycle, trust ladder, and personalization semantics.
   - **[`THREAT_MODEL.md`](THREAT_MODEL.md)** — tracked security and isolation threats, mitigations, and verification tests.
7. **[`ROADMAP_V2.md`](ROADMAP_V2.md)** — open technical workstreams, acceptance criteria, and genuine technical dependencies.
8. **[`../CONTRIBUTING.md`](../CONTRIBUTING.md)** & **[`../INDEPENDENCE_BOUNDARY.md`](../INDEPENDENCE_BOUNDARY.md)** — contributor workflow, CI branch-protection rules, and workspace boundaries.

## Open Contribution Policy

All tasks in [`ROADMAP_V2.md`](ROADMAP_V2.md) and open GitHub issues are open to **any qualified contributor or AI agent**. Tasks carry technical prerequisites and verification criteria only — never personal ownership, individual assignments, or role/agent locks.

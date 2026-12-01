# Paired dissent and correction persistence, #334 and #335

Both arms received identical event text, method versions and parameter hashes, three opportunities per cycle, seven cycles, and the same queue and model configuration. The manifest includes the actual scheduler limits. Each arm used its own principal and queue. Both received the same two public Tier-C corrections, and `stats` showed that both initial beliefs retired. Only the isolated control handler omitted the durable negative constraint. The deployed engine has no ablation switch.

| Criterion | Observation |
|---|---|
| Suppression over K=7 | The sticky arm produced zero persisted re-inferences of the measured rejected belief. The control produced one in each of cycles 1–7. UM8 was 0 and 1 respectively for this synthetic correction. |
| Unrelated work | Both arms produced an unrelated inferred artifact in each of the seven cycles. Each count required a successful scheduler outcome and a public `stats` read of an inferred artifact. |
| Recovery from interruption | The control interrupted a dispatch after its first committed receipt. Repeating the same work returned the same artifact ID. |
| Grounded lifting and erasure | A public Tier-C lift removed only the matching active constraint. Deleting its evidence reactivated that constraint. |

The PostgreSQL integration test compares the paired manifests and cycle sequences and exercises the production `ReflectionQueue`. `tests/integration/test_dissent_development_db.py::test_paired_public_dissent_uses_the_same_correction_and_seven_scheduler_cycles` passed with the repository fixtures. This is a deterministic development control over one corrected preference, not a population estimate or a G5b result.

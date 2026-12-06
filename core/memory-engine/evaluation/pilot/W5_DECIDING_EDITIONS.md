# Deciding-edition record: `own_P_prospective_v8` and `own_U_prospective_v2`

The two editions that decide W5's exit gates, and exactly what can and cannot be checked about them today.
`W5_PROSPECTIVE_FREEZE.md` remains the record for the earlier enrolled editions (`own_P_prospective_v1`,
`own_P_prospective_v2`, `own_U_prospective_v1`) and keeps their tabulated revisions and `split_gate_sha256` values.
Those editions are not the deciding ones; a quote from their G-TS bindings is not evidence about these.

**Authority.** Project Owner delegated autonomous release under `V2-D130` and `V2-D134`, extended by the owner's
2026-12-06 delegation recorded in [`W5_OWNER_DECISIONS.md`](W5_OWNER_DECISIONS.md). Execution identities are AI agent
roles and delegated cryptographic identities. **No independent human review or independent custody occurred.**

## Gate G-TS was not satisfied for these editions, and cannot be satisfied retroactively

`V2-D42` defines G-TS as J5 (`verify_frozen_splits`) + coverage + **J7/J8: a signed `PilotFreeze` at a git tag** + a
one-shot claim, and requires it **before** G5 runs. For `own_P_prospective_v8` and `own_U_prospective_v2` no signed
`PilotFreeze` existed at run time, and `V2-D42` itself records "no signed `PilotFreeze` exists" as the reason no
confirmatory run was authorised.

A signature written after scoring cannot establish that a pre-run gate occurred. So this record does **not** claim
G-TS. What it records is a **retrospective partition-integrity and coverage attestation**, which is a strictly weaker
thing: it can show that the bytes scored are the bytes committed, and that every cell was present — not that the
split was frozen and signed before the run. The attestation files carry `is_gate_g_ts: false` and
`gts_gate_satisfied: false` so that a reader consuming them alone cannot mistake them for the gate.

## Edition facts

| | Suite P (G5) | Suite U (G5b) |
| --- | --- | --- |
| Edition | `own_P_prospective_v8` | `own_U_prospective_v2` |
| Immutable revision | `a272ee60d0b1aa81e65da60778a236020cee0e97` | `a0c7f0d48710d36dfe3030d836fe1c1a9a87becf` |
| Cells | 384 expected / 384 observed / 384 predicted / 0 failed | 504 expected / 504 observed / 504 predicted / 0 failed |
| Grid rows | 6,912 (384 × 2 arms × 9 steps) | 34,272 (24 × 3 regimes × 7 arms × 68 slots) |
| Public partition | `768c86562b19df27363320a79d6ddd30b6bb89253ed94df167d1bc60e8b1dc20` | `67b3faa5ffd4b04bb9e596b0f065a9d74e04ac31cf08b051a43510c140598ad0` |
| Sealed partition | `1630b61a379af6831c64b2f332c09ae125d0392486dea89cf32671a282eb0c81` | `f7a1605b721a3820679f47a479d5b7bb4ea0c7652d9dc3f7a1348a5dba7edf01` |
| Generation digest | `be1dcc9f33b3473dbe11c4b74890a2c5a6969926e7a3924b9a17195710c2affe` | `f819963399de6add7092bf453e355220516ebd95a29b08b38ffda262b22b876c` |
| Grid digest | `dcdb7ec556bfd5903df94606fed196bcf41515728093b366cbab78314250b126` | `b92eeff19e49d26d782944209d64de763c75100081aa0aef890543889e08f91c` |
| Package digest | `dd4900802ab3d5d24156b5bafb6641862bf5846e6bf00cbb797784e51a960027` | `06d555e60f4820e49cda35a30abd671a30c1d2e5f1a20c7d80d9553fa8e71eae` |
| Provider plan | `f5d3f89b4bb0e5c435cdde436070131fa2f9d83e0f2eb23f0249be8818cdc4d0` | `9b56cf2064bf396f275837faca87824b0f258223e441be398d5877a7f60b531a` |
| Trace manifest | `4c45635cbca3276532057ac5010a311f1cc7b5f399f0e5420d1c85519cc59536`, 768 traces | not applicable — Suite U makes no external provider calls |
| Seed commitment | `771a20cfe56b4c25c1a5447802e0eff1fdc9d0aece5282df6fb93b791e0916fe`, preserved in `reports/w5/g5_v8_generation.json.gz` | **not retained**; no copy of this edition's generator metadata survives |
| Commitment time (before the sealed read) | `2026-12-06T00:57:51.704406Z` | `2026-12-04T19:41:05.002663Z` |
| Scoring completed | `2026-12-06T00:57:55.029988Z` | `2026-12-04T19:41:15.476434Z` |
| Verdict | `success`, 12/12 conditions | `success`, 11/11 conditions |
| `release_authorized` in the machinery's own record | `false` | `false` |

Generator parameters for P v8: four registers (`en_when`, `en_if`, `en_inverted`, `ar_when`) × two noise regimes
(`clean`, `noisy_distractor`), `support_count = 40`, `held_count = 136`, `control_count = 10`, roster
`p0000`–`p0383` — all from the preserved `reports/w5/g5_v8_generation.json.gz`. For U v2 the design (24 users
`u000`–`u023` × 3 regimes × 7 arms) comes from `W5_CONFIRMATORY_V3.md`; the scoring archive holds aggregates and
condition names only, **not** a user roster or arm list, and this record does not claim otherwise.

## The attestations

Computed, not transcribed: `scripts/w5_deciding_editions.py` reads each commitment, re-hashes the retained partitions
when they exist, re-checks the grid arithmetic, and writes one attestation per edition. Re-run with:

```bash
python scripts/w5_deciding_editions.py --run-dir ~/.w5-run/p10
```

| Suite | File | `attestation_sha256` | Verdict |
| --- | --- | --- | --- |
| P | `evaluation/pilot/deciding_editions/P.split_attestation.json` | `db26a42056676f783aa13a2ad88f51b51c970e5d7ff52e5d0919ff9a4f673717` | `partition_and_grid_verified` |
| U | `evaluation/pilot/deciding_editions/U.split_attestation.json` | `53ca7234f2a256caa11b4533ede0b4f7b48b2e195015c8cd9019e8594b07aeff` | `cited_only` |

**P v8 — verified from bytes.** The retained public partition hashes to `768c8656…` and the sealed partition to
`1630b61a…`; both equal the values committed at `00:57:51Z`, four seconds before scoring completed. The sealed
partition that was scored is therefore byte-identical to the one bound before it was opened — the strongest evidence
available without an independent witness, and still the publisher's own guarantee rather than a witness's. Coverage is
recomputed from the **committed** grid (`reports/w5/g5_v8_grid.json.gz`, 42 KB): its digest matches `dcdb7ec5…`, it holds
6,912 rows with 6,912 distinct coordinates, its principals equal the roster in `reports/w5/g5_v8_generation.json.gz`
(whose own digest matches `be1dcc9f…`), and every principal × 2 arms × 9 steps cell is present. The expected arms (`P`, `X-freeform`) and steps (`0`–`8`) are named in the script from the frozen design rather than read back out of the grid, so a grid cannot define its own expectations. Both archive digests are
over the *decompressed* bytes, so a fresh checkout can re-verify them.

**U v2 — cited only, and two defects named.** Its partition bytes are no longer on disk: the retained files carry
`95eb07da…` / `f57d09a2…`, which belong to a later generation. This record does **not** establish when or how the
deciding edition's bytes were removed — only that they are absent, so its split cannot be re-hashed. Separately, `p10` regenerated an edition under the **same name**
`own_U_prospective_v2` with different bytes, never scored — the digest, not the name, is the only safe identifier. The
scored result, commitment, 504/504/0 cell counts, 11/11 condition flags and the 34,272 = 504 × 68 row arithmetic are
recomputed from `reports/w5/confirmatory_v3_u.json.gz` and verified; the partition bytes, the raw grid and the per-user
scores that would let a reader replay the detailed contrasts do not survive. `V2-D134` requires retained pre-commitment bytes; **U v2 does not meet that
requirement**, and this record says so rather than treating the surviving archive as equivalent.

## Reproducibility boundary

A fresh checkout can re-verify: the generation and grid digests (both committed), the row and coordinate counts, the
roster, the commitment times, and the U archive aggregates. It **cannot** re-verify the partitions (host-local) or the
768 P traces (14 MB, host-local, retained at `~/.w5-run/p10/traces-*`), and it cannot re-verify U's split at all. The
state of the host at closure is therefore part of the evidence, and this record is the list of what depends on it.

## What this record does not satisfy

`evaluation/pilot/w5_release_package.py::ReleaseMetadata` requires an ACL snapshot digest, an access-ledger digest with
`unresolved_gaps: 0`, `acl_separation_verified`, `disjoint_lineage_verified`, and three reviewer attestations from
distinct trust paths, with owner authorization per suite. A single-owner project on one host cannot produce those
honestly, and the attestations carry `strict_release_package_satisfied: false`. The strict verifier rejects this
package by construction — the correct outcome. Filling those fields with plausible values would be fabrication.

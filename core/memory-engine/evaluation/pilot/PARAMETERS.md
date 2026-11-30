# Development pilot parameter record

**Status:** The original RL-100 provider-backed scope is retired for Pre-W5. PDP-1 is the authorized provider-free development replacement and is recorded in `PDP-1_PROTOCOL.md` and `pdp1_measurements.json`. PDP-1 values are frozen for the replacement development scope only. No confirmatory split was opened.

The normative selection functions are in `src/custom_memory_engine/pilot_rules.py` and the pre-registered procedures are in `evaluation/pilot_plan.md`.

| Parameter | Selection rule | Current status |
|---|---|---|
| `D-09` `B_mem` | Development composite coverage and budget | PDP-1 selected 2048 for synthetic replacement scope |
| `D-10` primary `k` | Development recall and effective-fit rule | PDP-1 selected 10 for synthetic replacement scope under the k-dependent fit rule |
| `D-11` `delta_pres` | Development paired differences and persistent-memory floor | PDP-1 measured 0.0257 for synthetic replacement scope |
| `D-12` `delta_luar` | Development LUAR differences and poisoning reduction | PDP-1 measured 0.0300 for synthetic replacement scope |
| `D-13` `u_star`, A8 share | Development P/A8 controls and test scenario count | PDP-1 synthetic controls: 0/50 P scenarios leaked, zero never-stated false positives, 50/50 A8 detections. At target N=50 the zero-event upper bound is 0.07112. Freeze pending. |
| `D-14` scenario counts | Development cluster variation and budget floor | PDP-1 selected 50 T and 50 G clusters for synthetic replacement scope |
| `D-21` B4 | Development adapter success, frozen models, token and cost cap | Graphiti retired from PDP-1. Local graph fixture uses the documented whitespace-delimited accounting rule |
| `D-22` LongMemEval coverage | Development cost projection and fixed seed 42 | LongMemEval retired from PDP-1. Local history replay projects 400 histories |

### Acquisition prerequisites for D-09, D-10, D-21 and D-22

J7 remains unsigned in `tests/integration/report.md`. `decisions/RL-010-scope-and-models.md` records supervisor approval as pending for the proposed USD 100 and 50 million input/output token ceilings, including USD 20 for development. The D-22 allocation depends on the remaining confirmatory budget. The harness dummy configuration and smoke projections cannot establish an approved allocation.

The baseline contract pins `gpt-4.1-mini-2025-04-14` and `BAAI/bge-small-en-v1.5` revision `5c38ec7c405ec4b44b94cc5a9bb96e735b38267a`. The checkout's default Python environment after frozen sync contains ONNX Runtime and lacks `graphiti_core` and `tiktoken`. Provider availability, embedding weights, a separate Graphiti worker and a live graph service remain unverified.

The LongMemEval adapter hashes and scans the complete source array before filtering selected IDs. Acquisition requires a separately provisioned, provenance-verified development-only source. No such input was supplied. D-09 also requires 20 Suite T development scenarios, D-10 needs P/A5/A6 rankings at the selected budget, D-21 needs five Suite T scenarios and five LongMemEval histories through B4, and D-22 needs metering across included ingestion passes on 20 stratified development histories. B4 inclusion remains undecided.

## Development evidence audit at `51072c6`

The cached `own_T_dev.json` and `own_G_dev.json` each contain 20 development scenarios. Their SHA-256 digests match the respective benchmark manifests. These files supply events, questions and gold labels. The audit found no paired system predictions, run manifests or metered campaign outputs for the seven decisions below.

| Decision | Evidence still needed |
|---|---|
| D-09 | P and B2h at 512, 1024 and 2048 tokens on eligible LongMemEval_S dev and T dev. Record P's Recall@10 and TAA, change-pair truncation and both projected budget totals. The current selector checks only USD and can return 512 even when that budget exceeds the cap. |
| D-10 | P, A5 and A6 recall and effective fit at k = 3, 5 and 10 under the selected D-09 budget. `select_primary_k` returns 3 when all fit ratios are below 0.90. That result lacks an admissible candidate under the registered rule. |
| D-11 | T present-state P/A2 pairs for all 20 scenarios and A2/B0 means on the same population. The margin uses the sample SD of scenario differences and the A2 gain over B0. |
| D-12 | G LUAR and ASR for P/A3 on the same 20 scenarios. Check mean ASR(A3) − ASR(P) ≥ 0.30 and absolute mean LUAR difference ≤ 0.05 before computing the margin. |
| D-14 | Sample SD of each of the four T/G endpoint contrasts, achievable count under both budget ceilings, expected half-width and non-tied cluster counts. The 50-scenario floor and the planned T ratio of 3 history to 3 present questions describe the design. Neither measures precision. |
| D-21 | Five T development scenarios and five LongMemEval_S development histories on Graphiti with the specified models. Record failures, calls and input/output tokens per ingested turn, then project both USD and tokens. RL-031's service tests scripted the model boundary. Missing probe evidence leaves inclusion undecided. |
| D-22 | Twenty stratified LongMemEval_S development histories with measured usage per history, one shared P/ablation extraction pass and independent B3 and included B4 ingestion. Section 2.8 projects all 500 histories and budgets dollars and tokens. `select_longmemeval_budget_plan` defaults to 400 and accepts only dollars. For example, at USD 0.10/history and USD 40 available it returns full coverage, while the registered formula gives `floor(400 × 40 / 50) = 320`. Resolve this discrepancy before recording coverage. |

The pinned LongMemEval_S source is the mixed `longmemeval_s_cleaned.json` at upstream commit `98d7416c24c778c2fee6e6f3006e7a073259d48f`. `research/benchmarks/common.py` hashes that file and parses rows before filtering IDs. The local cache contains the mixed S and oracle variants. No separately authenticated S development export was located. A permissible input needs its own content digest and provenance tying its membership to the frozen development assignment and its rows to that upstream S revision. The mixed-file fetcher and adapter cannot establish this under a zero-contact restriction.

The harness CLI selects `DummyAdapter`. In the real adapter factory, P and A2 are available labels, but assembly supplies neither an extractor nor a replay cache. `EngineAdapter._extract` then returns an empty tuple. The factory's accepted engine labels omit A3, A5 and A6. A genuine run needs labelled ablations and metered extraction with shared replay. A dummy run, synthetic statistical fixture or gold-derived prediction cannot fill a measurement row.

D-01 proposes a combined USD 100 and 50 million input/output tokens, with USD 20 for development. RL-010 records pending approval for paid execution. A campaign needs a shared reservation ledger with actual or conservatively bounded usage for failed and retried calls. D-21 allows at most one quarter of each aggregate cap. D-22's default allocation is USD 40 and 20 million tokens, subject to remaining budget and the registered minimum of 100 test histories. The local retrieval context count measures prompt fit, while provider usage supplies the cost projection.

Use `evaluation.stats.models.pair_observations` to join cluster, item and repeated-run identities, average repeats within item and weight clusters equally. Retain all 20 independent clusters and report ties, which reduce sign-flip resolution. The pilot helper functions accept shorter arrays and cannot establish completeness. The G4 null-suite scenario count and the number of threshold-qualified candidates are separate denominators. At 0/100 the scenario CP upper bound is 0.03621669. At 0/0 the candidate rate and both interval endpoints are undefined.

A signed `PilotFreeze` may record values only after the development measurements, the J7 matrix review, and the three genuine sign-offs are complete. The current package intentionally contains no signed values, no placeholder signatures, and no one-shot claim.

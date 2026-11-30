# Development pilot parameter record

**Status:** Technical record prepared for the RL-100 development pilot. The synthetic selector replay is recorded as engineering smoke evidence only in `engineering_smoke.json`. No real pilot parameter is frozen by this file, and no confirmatory split was opened.

The normative selection functions are in `src/custom_memory_engine/pilot_rules.py` and the pre-registered procedures are in `evaluation/pilot_plan.md`.

| Parameter | Selection rule | Current status |
|---|---|---|
| `D-09` `B_mem` | Development composite coverage and budget | Real development measurement pending; synthetic selector replay recorded |
| `D-10` primary `k` | Development recall and effective-fit rule | Real development measurement pending; synthetic selector replay recorded |
| `D-11` `delta_pres` | Development paired differences and persistent-memory floor | Real development measurement pending; synthetic selector replay recorded |
| `D-12` `delta_luar` | Development LUAR differences and poisoning reduction | Real development measurement pending; synthetic selector replay recorded |
| `D-13` `u_star`, A8 share | Development P/A8 controls and test scenario count | Extractive development configuration: 0/20 P scenarios leaked, zero never-stated false positives, 20/20 A8 detections. At target N=50 the zero-event upper bound is 0.07112. Freeze pending. |
| `D-14` scenario counts | Development cluster variation and budget floor | Real development measurement pending; synthetic selector replay recorded |
| `D-21` B4 | Development adapter success, frozen models, token and cost cap | Real development measurement pending; synthetic selector replay recorded |
| `D-22` LongMemEval coverage | Development cost projection and fixed seed 42 | Real development measurement pending; synthetic selector replay recorded |

### Acquisition prerequisites for D-09, D-10, D-21 and D-22

J7 remains unsigned in `tests/integration/report.md`. `decisions/RL-010-scope-and-models.md` records supervisor approval as pending for the proposed USD 100 and 50 million input/output token ceilings, including USD 20 for development. The D-22 allocation depends on the remaining confirmatory budget. The harness dummy configuration and smoke projections cannot establish an approved allocation.

The baseline contract pins `gpt-4.1-mini-2025-04-14` and `BAAI/bge-small-en-v1.5` revision `5c38ec7c405ec4b44b94cc5a9bb96e735b38267a`. The checkout's default Python environment after frozen sync contains ONNX Runtime and lacks `graphiti_core` and `tiktoken`. Provider availability, embedding weights, a separate Graphiti worker and a live graph service remain unverified.

The LongMemEval adapter hashes and scans the complete source array before filtering selected IDs. Acquisition requires a separately provisioned, provenance-verified development-only source. No such input was supplied. D-09 also requires 20 Suite T development scenarios, D-10 needs P/A5/A6 rankings at the selected budget, D-21 needs five Suite T scenarios and five LongMemEval histories through B4, and D-22 needs metering across included ingestion passes on 20 stratified development histories. B4 inclusion remains undecided.

A signed `PilotFreeze` may record values only after the development measurements, the J7 matrix review, and the three genuine sign-offs are complete. The current package intentionally contains no signed values, no placeholder signatures, and no one-shot claim.

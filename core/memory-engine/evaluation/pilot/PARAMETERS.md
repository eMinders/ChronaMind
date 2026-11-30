# Development pilot parameter record

**Status:** Technical record prepared for the RL-100 development pilot. The synthetic selector replay is recorded as engineering smoke evidence only in `engineering_smoke.json`. No real pilot parameter is frozen by this file, and no confirmatory split was opened.

The normative selection functions are in `src/custom_memory_engine/pilot_rules.py` and the pre-registered procedures are in `evaluation/pilot_plan.md`.

| Parameter | Selection rule | Current status |
|---|---|---|
| `D-09` `B_mem` | Development composite coverage and budget | Real development measurement pending; synthetic selector replay recorded |
| `D-10` primary `k` | Development recall and effective-fit rule | Real development measurement pending; synthetic selector replay recorded |
| `D-11` `delta_pres` | Development paired differences and persistent-memory floor | Real development measurement pending; synthetic selector replay recorded |
| `D-12` `delta_luar` | Development LUAR differences and poisoning reduction | Real development measurement pending; synthetic selector replay recorded |
| `D-13` `u_star`, A8 share | Development P/A8 controls and test scenario count | Technical target `u_star=0.10`, `min_a8_leak_share=0.80`, pending pilot evidence |
| `D-14` scenario counts | Development cluster variation and budget floor | Real development measurement pending; synthetic selector replay recorded |
| `D-21` B4 | Development adapter success, frozen models, token and cost cap | Real development measurement pending; synthetic selector replay recorded |
| `D-22` LongMemEval coverage | Development cost projection and fixed seed 42 | Real development measurement pending; synthetic selector replay recorded |

A signed `PilotFreeze` may record values only after the development measurements, the J7 matrix review, and the three genuine sign-offs are complete. The current package intentionally contains no signed values, no placeholder signatures, and no one-shot claim.

# Development pilot parameter record

**Status:** Technical record prepared for the RL-100 development pilot. No parameter is frozen by this file. No confirmatory split was opened.

The normative selection functions are in `src/custom_memory_engine/pilot_rules.py` and the pre-registered procedures are in `evaluation/pilot_plan.md`.

| Parameter | Selection rule | Current status |
|---|---|---|
| `D-09` `B_mem` | Development composite coverage and budget | Awaiting an authorized RL-100 dev run |
| `D-10` primary `k` | Development recall and effective-fit rule | Awaiting an authorized RL-100 dev run |
| `D-11` `delta_pres` | Development paired differences and persistent-memory floor | Awaiting an authorized RL-100 dev run |
| `D-12` `delta_luar` | Development LUAR differences and poisoning reduction | Awaiting an authorized RL-100 dev run |
| `D-13` `u_star`, A8 share | Development P/A8 controls and test scenario count | Technical target `u_star=0.10`, `min_a8_leak_share=0.80`, pending pilot evidence |
| `D-14` scenario counts | Development cluster variation and budget floor | Frozen split supplies 50 test scenarios per own suite, but RL-100 must record the rule output |
| `D-21` B4 | Development adapter success, frozen models, token and cost cap | Awaiting authorized B4 development probe |
| `D-22` LongMemEval coverage | Development cost projection and fixed seed 42 | Awaiting authorized development measurement |

A signed `PilotFreeze` may record values only after the development measurements, the J7 matrix review, and the three genuine sign-offs are complete. The current package intentionally contains no signed values, no placeholder signatures, and no one-shot claim.

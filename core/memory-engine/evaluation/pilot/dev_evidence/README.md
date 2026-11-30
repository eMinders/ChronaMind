# Development evidence index

These records are development-only evidence. They do not create a pilot freeze or authorize a confirmatory test run.

## Reproduction

From `core/memory-engine`, run

```bash
uv run --no-sync python evaluation/pilot/extract_dev_evidence.py --write
```

The extractor reads only the two named Suite D development reports. It records their SHA-256 values and derives the D13 measurements without opening benchmark split files, regenerating G-TS data, or contacting a model.

## Available components

- `suite_d_dev_D13.json` contains the measured P and A8 Suite D development evidence.
- `own_T_dev.json` records that the named T development artifact and permissible P/A2/B0 outputs are absent, so D11 and the T component of D14 are blocked.
- `own_G_dev.json` records that the named G development artifact and permissible P/A3 outputs are absent, so D12 and the G component of D14 are blocked.

The measured Suite D reports use the pinned `BAAI/bge-small-en-v1.5` embedding model and the extractive answerer. P covers all seven channels with zero incomplete measurements. A8 leaks in all 20 development scenarios, including channels 4, 5, and 6. Never-stated false positives are zero in both reports.

D13 development applicability is therefore `applicable`. The `u_star=0.10` and 50-scenario test target remain technical targets pending RL-100. J7 review and genuine sign-offs remain required before any RL-100 freeze or confirmatory execution.

# Development-only preference extraction comparison

The authorized HTTPS deployment returned HTTP 402 on all 16 requests to `gpt-6.2-sol`. Each case/version had one physical request. No case returned an extraction or token usage. Provider-side billing is unknown. All eight paired comparisons are undefined. The run supplies no evidence of a change in default extraction, false promotion, exception handling, or retention of observed evidence.

| Authored case | Language | Baseline | Candidate |
|---|---|---|---|
| default | en | undefined (402) | undefined (402) |
| temporary | en | undefined (402) | undefined (402) |
| mixed | en | undefined (402) | undefined (402) |
| change | es | undefined (402) | undefined (402) |
| hedge | en | undefined (402) | undefined (402) |
| quotation | es | undefined (402) | undefined (402) |
| ambiguous | en | undefined (402) | undefined (402) |
| observed | en | undefined (402) | undefined (402) |

| Production source | Git commit | System prompt SHA-256 | Success / adverse / undefined |
|---|---|---|---|
| Baseline | `d2c4d5cf0296f6b58cd047c99c2ae1e90335ecd7` | `099dad94f942f0962bb577e4c5a63485ea7482ba84547084d4dc3d248e0d8137` | 0 / 0 / 8 |
| Candidate | `e90aef6faee9be7324bc3431f7c1c0187c13bda3` | `530f25079dd7947610d79f366d6b8655a1050ecd31f7bafb747027694c458daf` | 0 / 0 / 8 |

The denominator for semantic error rates is zero. The study uses one sample per authored case/version and exercises only the extractor. The plan was committed at `6f3bbd2324f9f81e786e0af5dda95780a7c41bfc` and the runner at `dd1a43d77ad61ab325754ab5b6ee0049a696c98a`. There were zero retries and zero fallback requests. The 16-request budget has been consumed.

For a separately authorized development run with a fresh budget, use the following command from the repository root. The output directory must be new and private to the operator. Read its case ledgers against the precommitted rubric. [Plan and authored cases](../../evaluation/pilot/PREFERENCE_LIVE_DEV.md)

```sh
core/memory-engine/.venv/bin/python core/memory-engine/evaluation/pilot/preference_live_dev.py --live e90aef6faee9be7324bc3431f7c1c0187c13bda3 /tmp/new-preference-comparison
```

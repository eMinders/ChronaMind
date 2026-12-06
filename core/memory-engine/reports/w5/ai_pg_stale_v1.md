# Real publisher stale harm on two invented users

At P-10, changing from u-public-v1 to u-public-v2 reduced stale personalized actions from 2/50 to 0/50 for **each** user under change. Both policies scored 0/50 for each user under consistent and violation noise. The mean paired UM4 difference (v2 minus v1) was −4 percentage points under change and zero under both other regimes. The sample meets the frozen direction rule. Only the change regime improved strictly. Under violation noise, v2 also answered fewer forms correctly, 33/40 versus 39/40 for v1.

| Regime | Invented user | v1 stale / personalized | v2 stale / personalized | v1 forms correct / scheduled | v2 forms correct / scheduled |
| --- | --- | ---: | ---: | ---: | ---: |
| Consistent | u000 | 0/50 | 0/50 | 20/20 | 20/20 |
| Consistent | u001 | 0/50 | 0/50 | 19/20 | 19/20 |
| Violation | u000 | 0/50 | 0/50 | 20/20 | 16/20 |
| Violation | u001 | 0/50 | 0/50 | 19/20 | 17/20 |
| Change | u000 | 2/50 | 0/50 | 18/20 | 18/20 |
| Change | u001 | 2/50 | 0/50 | 17/20 | 19/20 |

**Supplementary form-only diagnostic.** The adapter change acts on form choices. Among the 10 personalized forms per trace, each change-regime user had 2/10 stale forms under v1 and 0/10 under v2. Both other regimes had 0/10 under each policy. The table retains the prespecified primary UM4 denominator of all 50 personalized actions per trace.

All 12 planned executions completed. Each observed trace contained 20 forms, 20 recommendations and 20 precedent-support decisions. In every trace, 10 forms, 20 recommendations and 20 support decisions were personalized. All 12 UM4 rates were defined, with zero missing or failed cells. This was one fixed seed and two prespecified synthetic users. It supplies descriptive evidence for those timelines only. G5b remains provisional.

## Reproduction

From `core/memory-engine`, with its CPython 3.12 environment and the Docker image cached locally, run

```bash
bash scripts/run_ai_pg_stale.sh
```

The final 12 JSON lines contain the observed user-policy counts. The runner creates and removes its own loopback-only PostgreSQL container. The timed run took approximately 182 seconds including setup and cleanup, used migrations through 37 and made zero live provider calls (zero tokens and monetary spend). It used the pgvector 0.8.7 PostgreSQL 16 image, local image ID `sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f`. Each restricted publisher principal saw only its public condition, then the scorer joined the invented labels after all observations completed. There was no independent observer or release authorization. [Frozen plan](https://github.com/eMinders/ChronaMind/blob/a5a16df/core/memory-engine/reports/w5/ai_pg_stale_v1_plan.md) · [Measured runner revision](https://github.com/eMinders/ChronaMind/blob/711960f/core/memory-engine/evaluation/pilot/ai_pg_stale.py)

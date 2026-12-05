# G5 precision and false-admission sensitivity

**513 is the first IID scenario count that meets the 0.05 candidate FAR ceiling with one affected scenario and all scenarios admitting.** At 512, rounding the upper bound to two decimals would hide the failure. At 1,024, five affected scenarios clear the ceiling if every scenario admits, while four already exceed it if only 819 admit. For prospective planning, use the expected P admission yield for FAR and the expected *joint* admission yield for paired precision. Freeze the design before sampling.

## PostgreSQL exercise

**20 passed in 90.88 s** across the five publisher cases and 15 public-runtime cases. Engine revision `909e3c45f0ec5cd3d3c71c8acbc618d87f88ec74`, CPython 3.12.16, PostgreSQL 16.16. The existing fixtures created invented observations and used deterministic provider doubles. Under the publisher's five fixture modes the tests assert 18 output rows each, nine per arm. Matched controls yield a verified slot in both arms. Biased controls leave the slot provisional. Null predictions leave empty slots while the scheduled probe still runs. An unchanged alternate world fails the flip. The full schedule yields one verified and three proposed slots per arm.

The public runtime tests exercise the same discovery text in both arms, including 32 discovery rows, 40 independent inference witnesses, 80 held-out observations and eight controls in the matched cases. P verifies both the facet and relation with matched controls and rejects both with biased controls. These fixtures establish engine behavior under prescribed inputs. They supply neither an IID performance sample nor a measured S9 effect.

Run from `core/memory-engine` with the engine environment installed. Docker selects a free loopback port (32769 in this run).

```sh
set -eu
cid=$(docker run --rm -d -p 127.0.0.1::5432 -e POSTGRES_USER=cme_test \
  -e POSTGRES_DB=cme_compatibility -e POSTGRES_PASSWORD=g5_local \
  pgvector/pgvector:0.8.7-pg16-bookworm)
trap 'docker stop "$cid" >/dev/null' EXIT
until docker exec "$cid" pg_isready -h 127.0.0.1 -U cme_test -d cme_compatibility >/dev/null; do sleep 1; done
addr=$(docker port "$cid" 5432/tcp)
export CME_TEST_DATABASE_URL="postgresql://cme_test:g5_local@$addr/cme_compatibility"
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -q -rs -n 3 \
  tests/integration/test_w5_pattern_publisher_db.py tests/integration/test_w5_public_runtime_db.py
```

## Count sensitivity

For `n` IID scenario draws with at most four qualified P slots each, `a` counts scenarios with any admission and `f` counts scenarios with any false admission. Candidate FAR estimates total false slots divided by total admitted slots. Its simultaneous one-sided 97.5% upper bound is `min(1, 4U/L)`, with separate one-sided 98.75% Clopper–Pearson limits `U` on affected incidence and `L` on admission incidence. The ratio is undefined when `a = 0`. Each row below is a hypothetical count configuration. The limit applies to the candidate ratio even when errors cluster within scenarios.

| Scenarios | Admitting | Affected | Ratio upper |
| ---: | ---: | ---: | ---: |
| 352 | 352 | 0 | 0.050107000 |
| 353 | 353 | 0 | 0.049964171 |
| 512 | 410 | 0 | 0.044965560 |
| 512 | 512 | 0 | 0.034381503 |
| 512 | 512 | 1 | 0.050016072 |
| 513 | 513 | 1 | 0.049918252 |
| 1,024 | 512 | 1 | 0.053515180 |
| 1,024 | 819 | 4 | 0.057000363 |
| 1,024 | 1,024 | 4 | 0.044090988 |
| 1,024 | 1,024 | 5 | 0.049888331 |
| 1,024 | 1,024 | 6 | 0.055526443 |

The independent beta-quantile calculation below agrees with the engine within `1e-10` on every table row. Scanning upward with all scenarios admitting gives first qualifying totals of 353, 513, 652 and 904 for zero, one, two and four affected respectively.

```sh
.venv/bin/python -B - <<'PY'
from scipy.stats import beta
from evaluation.pilot.w5_design_rehearsal import far_limit, sensitivity

def bound(f, a, n):
    u = 1 if f == n else beta.isf(.0125, f + 1, n - f)
    return min(1, 4 * u / beta.ppf(.0125, a, n - a + 1))

for f in (0, 1, 2, 4):
    print(f, next(n for n in range(max(f, 1), 1500) if bound(f, n, n) <= .05))
for n, a, f in [(352,352,0), (353,353,0), (512,410,0), (512,512,0),
                (512,512,1), (513,513,1), (1024,512,1), (1024,819,4),
                (1024,1024,4), (1024,1024,5), (1024,1024,6)]:
    b = bound(f, a, n)
    assert abs(b - far_limit(f, a, n)) < 1e-10
    print(n, a, f, format(b, '.9f'))
for pairs in (204, 512, 819):
    print(pairs, sensitivity(pairs, .5, .08, .4, .01, 1))
PY
```

S9 averages within-scenario precision differences only where both arms admit. At 1,024 total scenarios, the existing binary paired planning approximation assumes baseline precision .50, gain .08, correlation .40 and two-sided alpha .01. At 204, 512 and 819 defined pairs, estimated powers are .3169, .7735 and .9486. The corresponding 80% detectable gains are .1302, .0822 and .0650. Actual scenario precisions may be fractional and admission may select a different population. Fixed quotas also require a different FAR analysis. G5 remains open.

**Access scope.** Initial repository-wide text searches unintentionally reached the benchmark tree and returned historical utility source and report excerpts. All numbers above derive from the two named invented test modules or fresh arithmetic. This session cannot attest to clean-room eligibility.

"""Offline development planning. Pipe an independently cleared summary export to
`python -m evaluation.pilot.w5_dev_feasibility --sha256 HEX`. The digest must come
from independent review of the exact export. The program never resolves input paths.
Use `--schema` for the JSON contract. Repeat with alternative fixed sample counts.

Inputs are complete iid scenario/user clusters drawn from the proposed mixtures.
Each user's four scores are all-opportunity paired gains, equally averaged over the
three noise conditions, ordered as UM5 vs generic, UM5 vs static, UM6 and UM7.
The simulation resamples users jointly and approximates component tests with normal
critical values. Its result concerns the F4 efficacy conjunction only. It omits
safety, frontier, diversity and control decisions and finite-sample sign-flip and
percentile-bootstrap behavior. Validate transportability and these approximations
independently before choosing counts. An empirical pilot cannot model unseen harms.
"""

import argparse
import hashlib
import json
import math
import sys
from collections import Counter
from typing import Annotated, Literal

import numpy as np
from pydantic import Field, PositiveFloat, model_validator
from scipy.special import ndtr, ndtri

from evaluation.pilot.w5_design_rehearsal import far_limit
from evaluation.pilot.w5_dev_budget import Name, Record, Tariff, Unit, budget

Count = Annotated[int, Field(ge=0, le=4)]
Gain = Annotated[float, Field(ge=-1, le=1)]


class Scenario(Record):
    cluster: Name
    register_name: Name = Field(alias="register")
    noise: Name
    p_admitted: Count
    p_false: Count
    x_admitted: Count
    x_false: Count

    @model_validator(mode="after")
    def check_counts(self):
        if self.p_false > self.p_admitted or self.x_false > self.x_admitted:
            raise ValueError("false_exceeds_admitted")
        return self


class User(Record):
    cluster: Name
    gains: tuple[Gain, Gain, Gain, Gain]


class Export(Record):
    split: Literal["development"]
    evidence: Literal["invented", "metered_development"]
    eligibility_record: Name
    reconciliation_record: Name
    scorer_revision: Name
    tariff: Tariff
    elapsed_seconds: PositiveFloat
    scenarios: Annotated[list[Scenario], Field(min_length=2)]
    users: Annotated[list[User], Field(min_length=2)]
    units: list[Unit]


def analyze(raw: bytes, sha256: str, n_p: int = 1024, n_u: int = 256, draws: int = 2000, seed: int = 5003) -> dict:
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise ValueError("development_export_digest_mismatch")
    data = Export.model_validate_json(raw)
    if min(n_u, n_p, draws) < 2:
        raise ValueError("insufficient_design_size")
    scenarios = [s.cluster for s in data.scenarios]
    users = [u.cluster for u in data.users]
    if len(set(scenarios)) != len(scenarios) or len(set(users)) != len(users):
        raise ValueError("duplicate_cluster")
    costs = budget(data.units, scenarios, users, n_p, n_u, data.tariff, data.elapsed_seconds)
    cells = Counter({k: 0 for k in ("both", "P_only", "X_only", "neither")})
    strata = Counter()
    differences = []
    for s in data.scenarios:
        strata[s.register_name, s.noise] += 1
        if s.p_admitted and s.x_admitted:
            cells["both"] += 1
            differences.append(s.x_false / s.x_admitted - s.p_false / s.p_admitted)
        else:
            cells["P_only" if s.p_admitted else "X_only" if s.x_admitted else "neither"] += 1

    def project(count: int) -> float:
        return n_p * count / len(scenarios)

    expected = project(cells["both"])
    admitting = math.floor(project(cells["both"] + cells["P_only"]))
    affected = math.ceil(project(sum(s.p_false > 0 for s in data.scenarios)))
    # Round admissions down and affected up. The same expected count can straddle an integer.
    upper = far_limit(affected, admitting, n_p) if affected <= admitting else None
    s9_se = np.std(differences, ddof=1) / math.sqrt(expected) if len(differences) >= 2 else None
    gains = np.asarray([u.gains for u in data.users])
    covariance = np.cov(gains.T)
    se = np.sqrt(np.diag(covariance) / n_u)
    rng = np.random.Generator(np.random.PCG64(seed))
    passed = 0
    # Fixed development-estimated SE (including heterogeneous users); each sampled
    # index selects all four contrasts. Zero empirical variance cannot justify power.
    if (se > 0).all():
        for _ in range(draws):
            effect = gains[rng.integers(len(users), size=n_u)].mean(axis=0)
            p = 2 * ndtr(-np.abs(effect / se))
            slots = sorted((max(p[:2]), max(p[2:])))
            passed += int((effect > 0).all() and slots[0] < 0.05 / 6 and slots[1] < 0.05 / 5)
        power = passed / draws
    else:
        power = None
    return dict(
        export_sha256=sha256,
        evidence=data.evidence,
        eligibility_record=data.eligibility_record,
        reconciliation_record=data.reconciliation_record,
        scorer_revision=data.scorer_revision,
        design=dict(scenarios=n_p, users=n_u, draws=draws, pcg64_seed=seed),
        admission_cells=dict(cells),
        development_mixture=[dict(register=k[0], noise=k[1], count=v) for k, v in sorted(strata.items())],
        expected_defined_pairs=expected,
        S9_MDE80_at_first_Holm=float(s9_se * (ndtri(0.995) + ndtri(0.8))) if s9_se is not None and s9_se > 0 else None,
        projected_FAR_upper_at_rounded_counts=upper,
        projected_admitting=admitting,
        projected_affected=affected,
        user_component_means=gains.mean(axis=0).tolist(),
        user_covariance=covariance.tolist(),
        F4_MDE80_at_first_Holm=[float(v * (ndtri(1 - 0.05 / 12) + ndtri(0.8))) if v > 0 else None for v in se],
        approximate_joint_F4_efficacy_power=power,
        simulation_standard_error=math.sqrt(power * (1 - power) / draws) if power is not None else None,
        budget=costs,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--sha256")
    source.add_argument("--schema", action="store_true")
    parser.add_argument("--scenarios", type=int, default=1024)
    parser.add_argument("--users", type=int, default=256)
    parser.add_argument("--draws", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=5003)
    args = parser.parse_args()
    report = (
        Export.model_json_schema()
        if args.schema
        else analyze(sys.stdin.buffer.read(), args.sha256, args.scenarios, args.users, args.draws, args.seed)
    )
    print(json.dumps(report, sort_keys=True, allow_nan=False))

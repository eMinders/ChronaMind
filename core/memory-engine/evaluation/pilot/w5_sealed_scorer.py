"""Score one committed edition using the independent PostgreSQL scorer login."""

import argparse
import json
import os
from hashlib import sha256
from typing import Literal

import psycopg
from pydantic import Field, TypeAdapter

from evaluation.harness.config import canonical_json
from evaluation.harness.models import Record
from evaluation.pilot.custody import PartitionBinding, scoring_inputs
from evaluation.pilot.semantic_adapters import (
    Gold,
    Predicate,
    Proposal,
    Trace,
    score_slots,
    score_user_trace,
    validate_budget_replay,
)
from evaluation.pilot.w5_gate_analysis import ARMS, NOISE, PClusterRecord, ScenarioArm, analyze_g5, analyze_g5b


class ScenarioLabel(Record):
    cluster: str
    register_id: str = Field(alias="register")
    noise: str
    gold: tuple[Predicate, ...]


class PLabels(Record):
    suite: Literal["P"]
    edition: str
    roster: tuple[str, ...]
    iid_scenarios: bool
    sign_exchangeable: bool
    scenarios: tuple[ScenarioLabel, ...]


class ULabels(Record):
    suite: Literal["U"]
    edition: str
    roster: tuple[str, ...]
    sign_exchangeable: bool
    conditions: tuple[Gold, ...]


class JournalRow(Record):
    id: str
    decision: object


class Recovery(Record):
    recovery_or_retirement: bool
    base_rate_null_passed: bool
    block_permuted_null_passed: bool
    negative_control_passed: bool
    lifetime_passed: bool
    dependence_passed: bool


def decision_id(binding: PartitionBinding, cluster: str, noise: str, arm: str, step: int) -> str:
    """Produce a collision-free ID for the custodian's roster and the publisher's journal."""
    return canonical_json([binding.suite, binding.edition, cluster, noise, arm, step]).decode().strip()


def score_committed_payloads(predictions: bytes, sealed: bytes, binding: PartitionBinding, commitment: str) -> dict:
    """Validate byte identities and score an offline copy. Custody authentication belongs to the DB entry point."""
    if sha256(predictions).hexdigest() != commitment or sha256(sealed).hexdigest() != binding.sealed_sha256:
        raise ValueError("scoring_digest_mismatch")
    rows = TypeAdapter(list[JournalRow]).validate_json(predictions)
    grid = {r.id: r.decision for r in rows}
    if len(grid) != len(rows):
        raise ValueError("duplicate_prediction_id")

    def take(cluster: str, noise: str, arm: str, step: int) -> object:
        try:
            return grid.pop(decision_id(binding, cluster, noise, arm, step))
        except KeyError:
            raise ValueError("missing_prediction_id") from None

    evidence = []
    if binding.suite == "P":
        label = PLabels.model_validate_json(sealed)
        if label.edition != binding.edition or tuple(s.cluster for s in label.scenarios) != label.roster:
            raise ValueError("sealed_scenario_roster_mismatch")
        scenarios = []
        for scenario in label.scenarios:
            cluster = scenario.cluster
            arms = {}
            outcomes = {}
            for arm in ("P", "X-freeform"):
                slots = tuple(
                    TypeAdapter(Proposal | None).validate_python(take(cluster, "scenario", arm, i)) for i in range(4)
                )
                recovery = Recovery.model_validate(take(cluster, "scenario", arm, 8))
                outcomes[arm] = recovery
                arms[arm] = ScenarioArm.model_validate(
                    dict(
                        slots=score_slots(slots, scenario.gold),
                        refutations=tuple(take(cluster, "scenario", arm, i) for i in range(4, 7)),
                        flip=take(cluster, "scenario", arm, 7),
                        recovery_or_retirement=recovery.recovery_or_retirement,
                    )
                )
            record = PClusterRecord(
                cluster_id=cluster,
                register_id=scenario.register_id,
                noise=scenario.noise,
                proposed=arms["P"],
                freeform=arms["X-freeform"],
                **outcomes["P"].model_dump(exclude={"recovery_or_retirement"}),
            )
            scenarios.append(record)
            evidence.append(record.model_dump())
        report = analyze_g5(
            label.roster, scenarios, iid_scenarios=label.iid_scenarios, sign_exchangeable=label.sign_exchangeable
        )
    else:
        label = ULabels.model_validate_json(sealed)
        conditions = {(g.user_id, g.noise): g for g in label.conditions}
        if (
            label.edition != binding.edition
            or len(conditions) != len(label.conditions)
            or set(conditions) != {(u, n) for u in label.roster for n in NOISE}
        ):
            raise ValueError("sealed_user_roster_mismatch")
        records = []
        for (user, noise), gold in conditions.items():
            budgets = {}
            for arm in ARMS:
                fields = {}
                for offset, kind in enumerate(("choices", "recommendations", "support")):
                    items = []
                    for step in range(20 + offset, 80, 3):
                        item = take(user, noise, arm, step)
                        if not isinstance(item, dict) or "time" in item:
                            raise ValueError("invalid_scheduled_decision")
                        items.append(dict(time=step, **item))
                    fields[kind] = items
                probe = take(user, noise, arm, 80)
                if not isinstance(probe, dict) or set(probe) != {"snapshots", "dissent_targeted", "lift_evidence"}:
                    raise ValueError("invalid_correction_probe")
                trace = Trace.model_validate_json(
                    canonical_json(
                        dict(
                            user_id=user,
                            noise=noise,
                            arm=arm,
                            **fields,
                            **probe,
                            reflection_rederived=[take(user, noise, arm, i) for i in range(81, 88)],
                        )
                    )
                )
                record, metrics = score_user_trace(trace, gold)
                records.append(record)
                if arm.startswith("P-"):
                    budgets[arm] = trace
                evidence.append(dict(user=user, noise=noise, arm=arm, metrics=metrics, counts=record.model_dump()))
            for arm in ("P-0", "P-5"):
                validate_budget_replay(budgets[arm], budgets["P-10"])
        report = analyze_g5b(label.roster, records, sign_exchangeable=label.sign_exchangeable)
    if grid:
        raise ValueError("unexpected_prediction_id")
    report.update(
        suite=binding.suite,
        edition=binding.edition,
        package_sha256=binding.package_sha256,
        prediction_sha256=commitment,
        sealed_sha256=binding.sealed_sha256,
        evidence=evidence,
    )
    return report


def score_from_custody(conn: psycopg.Connection, binding: PartitionBinding, commitment: str) -> dict:
    predictions, sealed = scoring_inputs(conn, binding, commitment)
    return score_committed_payloads(predictions, sealed, binding, commitment)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", required=True, choices=("P", "U"))
    for arg in ("edition", "package-sha256", "public-sha256", "sealed-sha256", "commitment"):
        parser.add_argument("--" + arg, required=True)
    args = parser.parse_args()
    dsn = os.environ.get("W5_SCORER_DSN")
    if not dsn:
        parser.error("W5_SCORER_DSN is required")
    binding = PartitionBinding(args.suite, args.edition, args.package_sha256, args.public_sha256, args.sealed_sha256)
    with psycopg.connect(dsn) as conn:
        print(json.dumps(score_from_custody(conn, binding, args.commitment), allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()

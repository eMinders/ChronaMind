"""Score one committed edition using the independent PostgreSQL scorer login."""

import argparse
import json
import os
from hashlib import sha256
from pathlib import Path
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
from evaluation.pilot.w5_execution_evidence import Digest, ExecutionAudit, Observations, SignedExecution
from evaluation.pilot.w5_gate_analysis import ARMS, NOISE, PClusterRecord, ScenarioArm, analyze_g5, analyze_g5b


class ScenarioLabel(Record):
    cluster: str
    register_id: str = Field(alias="register")
    noise: str
    gold: tuple[Predicate, ...]


class EnrolledLabels(Record):
    # Bound to the release package through the custodian's pre-exposure partition digest.
    observer_allowed_signers_sha256: Digest


class PLabels(EnrolledLabels):
    suite: Literal["P"]
    edition: str
    roster: tuple[str, ...]
    iid_scenarios: bool
    sign_exchangeable: bool
    scenarios: tuple[ScenarioLabel, ...]


class ULabels(EnrolledLabels):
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


def score_committed_payloads(
    predictions: bytes,
    sealed: bytes,
    binding: PartitionBinding,
    commitment: str,
    *,
    execution: SignedExecution | None = None,
) -> dict:
    """Authenticate independent observations before interpreting the sealed copy."""
    if execution is None:
        raise ValueError("independent_execution_audit_required")
    audit = execution.authenticate(binding, commitment)
    return _score(predictions, sealed, binding, commitment, audit, sha256(execution.payload).hexdigest())


def _score(
    predictions: bytes,
    sealed: bytes,
    binding: PartitionBinding,
    commitment: str,
    audit: ExecutionAudit,
    audit_sha256: str,
) -> dict:
    observations = Observations(audit)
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
        if label.observer_allowed_signers_sha256 != audit.observer_allowed_signers_sha256:
            raise ValueError("unenrolled_execution_observer")
        if label.edition != binding.edition or tuple(s.cluster for s in label.scenarios) != label.roster:
            raise ValueError("sealed_scenario_roster_mismatch")
        scenarios = []
        for scenario in label.scenarios:
            cluster = scenario.cluster
            arms = {}
            outcomes = {}
            control_evidence = {}
            for arm in ("P", "X-freeform"):
                slots = tuple(
                    TypeAdapter(Proposal | None).validate_python(take(cluster, "scenario", arm, i)) for i in range(4)
                )
                claimed_recovery = Recovery.model_validate(take(cluster, "scenario", arm, 8))
                observed = observations.take(
                    cluster, "scenario", arm, canonical_json([p.model_dump() if p else None for p in slots])
                )
                audited = observations.scenario(observed, slots)
                checks = audited.passed
                control_evidence[arm] = dict(
                    scenario_probes=audited.probes,
                    # None denotes a slot to which verification controls do not apply.
                    slot_controls=[audited.by_slot.get(i) for i in range(len(slots))],
                )
                recovery = Recovery(
                    recovery_or_retirement=checks[4],
                    base_rate_null_passed=checks[5],
                    block_permuted_null_passed=checks[6],
                    negative_control_passed=checks[7],
                    lifetime_passed=checks[8],
                    dependence_passed=checks[9],
                )
                flags = tuple(take(cluster, "scenario", arm, i) for i in range(4, 8))
                if (
                    any(claim is not checked for claim, checked in zip(flags, checks[:4], strict=True))
                    or claimed_recovery != recovery
                ):
                    raise ValueError("publisher_control_mismatch")
                outcomes[arm] = recovery
                arms[arm] = ScenarioArm.model_validate(
                    dict(
                        slots=score_slots(slots, scenario.gold),
                        refutations=checks[:3],
                        flip=checks[3],
                        recovery_or_retirement=recovery.recovery_or_retirement,
                    )
                )
            # Every required control is a property of the paired study. A
            # comparator failure must block support even when P passes.
            comparator = arms["X-freeform"]
            paired_proposed = arms["P"].model_copy(
                update={
                    "refutations": tuple(
                        left and right
                        for left, right in zip(arms["P"].refutations, comparator.refutations, strict=True)
                    ),
                    "flip": arms["P"].flip and comparator.flip,
                    "recovery_or_retirement": arms["P"].recovery_or_retirement and comparator.recovery_or_retirement,
                }
            )
            paired_controls = {
                name: getattr(outcomes["P"], name) and getattr(outcomes["X-freeform"], name)
                for name in (
                    "base_rate_null_passed",
                    "block_permuted_null_passed",
                    "negative_control_passed",
                    "lifetime_passed",
                    "dependence_passed",
                )
            }
            record = PClusterRecord(
                cluster_id=cluster,
                register_id=scenario.register_id,
                noise=scenario.noise,
                proposed=paired_proposed,
                freeform=arms["X-freeform"],
                **paired_controls,
            )
            scenarios.append(record)
            evidence.append(dict(**record.model_dump(), control_evidence=control_evidence))
        report = analyze_g5(
            label.roster, scenarios, iid_scenarios=label.iid_scenarios, sign_exchangeable=label.sign_exchangeable
        )
    else:
        label = ULabels.model_validate_json(sealed)
        if label.observer_allowed_signers_sha256 != audit.observer_allowed_signers_sha256:
            raise ValueError("unenrolled_execution_observer")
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
            probe_predicates = set()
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
                observed = observations.take(
                    user, noise, arm, canonical_json(dict(**fields, snapshots=probe["snapshots"]))
                )
                targeted, rederived, lifted = observations.correction(observed)
                if targeted and arm in ("P-10", "X-nosticky"):
                    probe_predicates.add(observed.correction[0].target.predicate)
                    if len(probe_predicates) > 1:
                        raise ValueError("unpaired_correction_predicate")
                cycles = [take(user, noise, arm, i) for i in range(81, 88)]
                if (
                    probe["dissent_targeted"] is not targeted
                    or probe["lift_evidence"] is not lifted
                    or any(claim is not checked for claim, checked in zip(cycles, rederived, strict=True))
                ):
                    raise ValueError("publisher_correction_mismatch")
                trace = Trace.model_validate_json(
                    canonical_json(
                        dict(
                            user_id=user,
                            noise=noise,
                            arm=arm,
                            **fields,
                            snapshots=probe["snapshots"],
                            dissent_targeted=targeted,
                            lift_evidence=lifted,
                            reflection_rederived=rederived,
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
    if observations.arms:
        raise ValueError("unexpected_observed_arm")
    if grid:
        raise ValueError("unexpected_prediction_id")
    report.update(
        suite=binding.suite,
        edition=binding.edition,
        package_sha256=binding.package_sha256,
        prediction_sha256=commitment,
        sealed_sha256=binding.sealed_sha256,
        execution_audit_sha256=audit_sha256,
        evidence=evidence,
    )
    return report


def score_from_custody(conn: psycopg.Connection, binding: PartitionBinding, commitment: str) -> dict:
    # Scorer-service configuration. Only the independent observer writes the archive.
    archive = os.environ.get("W5_OBSERVER_ARCHIVE")
    trust = os.environ.get("W5_OBSERVER_ALLOWED_SIGNERS")
    if not archive or not trust:
        raise ValueError("independent_execution_audit_required")
    if len(commitment) != 64 or any(c not in "0123456789abcdef" for c in commitment):
        raise ValueError("invalid_prediction_digest")
    path = Path(archive) / (commitment + ".json")
    execution = SignedExecution(path.read_bytes(), path.with_suffix(".json.sig"), Path(trust))
    audit = execution.authenticate(binding, commitment)
    predictions, sealed = scoring_inputs(conn, binding, commitment)
    return _score(predictions, sealed, binding, commitment, audit, sha256(execution.payload).hexdigest())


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

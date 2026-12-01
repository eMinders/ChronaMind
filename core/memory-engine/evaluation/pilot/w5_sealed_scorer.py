"""Authenticated, custody-backed scorer for the prospective W5 study.

The command accepts no prediction or gold files. It claims no edition and creates
no authority. An enrolled scorer connection supplies the two committed payloads
through :func:`custody.scoring_inputs`, after which this module validates the
frozen typed envelope and runs both semantic adapters and gate analyses.
"""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from psycopg import Connection, connect
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from evaluation.pilot.custody import PartitionBinding, scoring_inputs
from evaluation.pilot.semantic_adapters import (
    Gold,
    Predicate,
    Proposal,
    Trace,
    score_slots,
    score_user_trace,
)
from evaluation.pilot.w5_gate_analysis import (
    ARMS,
    NOISE,
    PClusterRecord,
    ScenarioArm,
    UArmRecord,
    analyze_g5,
    analyze_g5b,
)


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CustodyEnvelope(FrozenModel):
    suite: Literal["P", "U"]
    edition: str = Field(min_length=1)
    package_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    commitment: str = Field(pattern=r"^[0-9a-f]{64}$")
    rows: tuple[dict[str, Any], ...]


class ScoreSpec(FrozenModel):
    suite: Literal["P", "U"]
    edition: str = Field(min_length=1)
    package_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    public_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    sealed_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    commitment: str = Field(pattern=r"^[0-9a-f]{64}$")
    frozen_roster: tuple[str, ...] = Field(min_length=1)
    iid_scenarios: bool = False
    sign_exchangeable: bool = False

    def binding(self) -> PartitionBinding:
        return PartitionBinding(
            suite=self.suite,
            edition=self.edition,
            package_sha256=self.package_sha256,
            public_sha256=self.public_sha256,
            sealed_sha256=self.sealed_sha256,
        )


@dataclass(frozen=True)
class ScoredStudy:
    report: dict[str, Any]


def _json_payload(payload: bytes, name: str) -> CustodyEnvelope:
    try:
        value = json.loads(payload)
        return CustodyEnvelope.model_validate(value)
    except (UnicodeDecodeError, json.JSONDecodeError, ValidationError) as exc:
        raise ValueError(f"invalid_{name}_envelope") from exc


def _check_envelope(envelope: CustodyEnvelope, spec: ScoreSpec, *, name: str) -> None:
    if (envelope.suite, envelope.edition, envelope.package_sha256, envelope.commitment) != (
        spec.suite,
        spec.edition,
        spec.package_sha256,
        spec.commitment,
    ):
        raise ValueError(f"{name}_binding_mismatch")
    if len(set(spec.frozen_roster)) != len(spec.frozen_roster) or any(not item.strip() for item in spec.frozen_roster):
        raise ValueError("invalid_frozen_roster")


def _row_map(
    rows: Sequence[dict[str, Any]], key: str, roster: tuple[str, ...], name: str
) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        identifier = row.get(key)
        if not isinstance(identifier, str) or identifier in result:
            raise ValueError(f"duplicate_or_invalid_{name}_identity")
        result[identifier] = row
    if set(result) != set(roster) or len(rows) != len(roster):
        raise ValueError(f"incomplete_or_overflowing_{name}_roster")
    return result


def _scenario_arm(value: Any, gold: tuple[Predicate, ...]) -> ScenarioArm:
    if not isinstance(value, list) or len(value) != 4:
        raise ValueError("invalid_scenario_slots")
    slots = score_slots(tuple(None if item is None else Proposal.model_validate(item) for item in value), gold)
    return ScenarioArm(
        slots=slots,
        refutations=(False, False, False),
        flip=False,
        recovery_or_retirement=False,
    )


def _trace_value(value: dict[str, Any]) -> dict[str, Any]:
    converted = dict(value)
    for key in ("choices", "recommendations", "snapshots", "reflection_rederived"):
        if isinstance(converted.get(key), list):
            converted[key] = tuple(converted[key])
    if isinstance(converted.get("support"), list):
        converted["support"] = tuple(
            {
                **item,
                "precedents": (
                    tuple(item["precedents"]) if isinstance(item.get("precedents"), list) else item.get("precedents")
                ),
            }
            for item in converted["support"]
        )
    return converted


def _gold_value(value: dict[str, Any]) -> dict[str, Any]:
    converted = dict(value)
    for key in ("snapshots",):
        if isinstance(converted.get("preferences", {}).get(key), list):
            preferences = dict(converted["preferences"])
            preferences[key] = tuple(preferences[key])
            converted["preferences"] = preferences
    for key in ("form_targets", "accepted_options", "required_precedents", "stale_options"):
        if isinstance(converted.get(key), dict):
            converted[key] = {
                int(item): (tuple(options) if key != "form_targets" else options)
                for item, options in converted[key].items()
            }
    return converted


def _p_report(predictions: CustodyEnvelope, sealed: CustodyEnvelope, spec: ScoreSpec) -> dict[str, Any]:
    predicted = _row_map(predictions.rows, "cluster_id", spec.frozen_roster, "scenario")
    labels = _row_map(sealed.rows, "cluster_id", spec.frozen_roster, "sealed_scenario")
    records: list[PClusterRecord] = []
    evidence: list[dict[str, Any]] = []
    for cluster_id in spec.frozen_roster:
        prediction, label = predicted[cluster_id], labels[cluster_id]
        if prediction.get("register_id") != label.get("register_id") or prediction.get("noise") != label.get("noise"):
            raise ValueError("scenario_register_or_noise_mismatch")
        gold = tuple(Predicate.model_validate(item) for item in label.get("gold", []))
        proposed = _scenario_arm(prediction.get("proposed"), gold)
        freeform = _scenario_arm(prediction.get("freeform"), gold)
        controls = prediction.get("controls")
        if not isinstance(controls, dict) or set(controls) != {
            "refutations",
            "flip",
            "recovery_or_retirement",
            "base_rate_null_passed",
            "block_permuted_null_passed",
            "negative_control_passed",
            "lifetime_passed",
            "dependence_passed",
        }:
            raise ValueError("incomplete_control_evidence")
        if not isinstance(controls["refutations"], list) or len(controls["refutations"]) != 3:
            raise ValueError("incomplete_control_evidence")
        proposed = proposed.model_copy(
            update={
                "refutations": tuple(controls["refutations"]),
                "flip": controls["flip"],
                "recovery_or_retirement": controls["recovery_or_retirement"],
            }
        )
        records.append(
            PClusterRecord(
                cluster_id=cluster_id,
                register_id=label["register_id"],
                noise=label["noise"],
                proposed=proposed,
                freeform=freeform,
                base_rate_null_passed=controls["base_rate_null_passed"],
                block_permuted_null_passed=controls["block_permuted_null_passed"],
                negative_control_passed=controls["negative_control_passed"],
                lifetime_passed=controls["lifetime_passed"],
                dependence_passed=controls["dependence_passed"],
            )
        )
        evidence.append(
            {
                "cluster_id": cluster_id,
                "register_id": label["register_id"],
                "noise": label["noise"],
                "proposed_slots": proposed.slots,
                "freeform_slots": freeform.slots,
                "controls": controls,
            }
        )
    report = analyze_g5(
        spec.frozen_roster,
        records,
        iid_scenarios=spec.iid_scenarios,
        sign_exchangeable=spec.sign_exchangeable,
    )
    report.update(
        suite="P",
        edition=spec.edition,
        scenario_evidence=evidence,
        thresholds={"far_ratio_upper": 0.05, "precision_alpha": 0.05},
    )
    return report


def _u_report(predictions: CustodyEnvelope, sealed: CustodyEnvelope, spec: ScoreSpec) -> dict[str, Any]:
    predicted = _row_map(predictions.rows, "user_id", spec.frozen_roster, "user")
    labels = _row_map(sealed.rows, "user_id", spec.frozen_roster, "sealed_user")
    records: list[UArmRecord] = []
    evidence: list[dict[str, Any]] = []
    for user_id in spec.frozen_roster:
        prediction, label = predicted[user_id], labels[user_id]
        traces = prediction.get("traces")
        golds = label.get("golds")
        if not isinstance(traces, list) or not isinstance(golds, list):
            raise ValueError("incomplete_user_arm_evidence")
        if len(traces) != len(golds) or len(traces) != len(NOISE) * len(ARMS):
            raise ValueError("incomplete_user_arm_evidence")
        for trace_value, gold_value in zip(traces, golds, strict=True):
            trace = Trace.model_validate(_trace_value(trace_value))
            gold = Gold.model_validate(_gold_value(gold_value))
            if trace.user_id != user_id or gold.user_id != user_id or trace.noise != gold.noise:
                raise ValueError("user_noise_identity_mismatch")
            row, metrics = score_user_trace(trace, gold)
            records.append(row)
            evidence.append({"user_id": user_id, "noise": trace.noise, "arm": trace.arm, "metrics": metrics})
    report = analyze_g5b(spec.frozen_roster, records, sign_exchangeable=spec.sign_exchangeable)
    report.update(
        suite="U",
        edition=spec.edition,
        user_evidence=evidence,
        thresholds={"stale_rate_delta_upper": 0.02, "f4_alpha": 0.05},
    )
    return report


def score_committed_payloads(prediction_bytes: bytes, sealed_bytes: bytes, spec: ScoreSpec) -> ScoredStudy:
    predictions = _json_payload(prediction_bytes, "prediction")
    sealed = _json_payload(sealed_bytes, "sealed")
    _check_envelope(predictions, spec, name="prediction")
    _check_envelope(sealed, spec, name="sealed")
    report = _p_report(predictions, sealed, spec) if spec.suite == "P" else _u_report(predictions, sealed, spec)
    report["custody"] = {
        "suite": spec.suite,
        "edition": spec.edition,
        "package_sha256": spec.package_sha256,
        "commitment": spec.commitment,
        "authenticated_input": True,
    }
    return ScoredStudy(report=report)


def score_from_custody(conn: Connection, spec: ScoreSpec) -> ScoredStudy:
    if conn.info.transaction_status.name != "IDLE":
        raise ValueError("idle_custody_connection_required")
    prediction_bytes, sealed_bytes = scoring_inputs(conn, spec.binding(), spec.commitment)
    return score_committed_payloads(prediction_bytes, sealed_bytes, spec)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("suite", "edition", "package-sha256", "public-sha256", "sealed-sha256", "commitment"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--roster", action="append", required=True, help="Repeat once per frozen cluster or user")
    parser.add_argument("--iid-scenarios", action="store_true")
    parser.add_argument("--sign-exchangeable", action="store_true")
    parser.add_argument("--dsn-env", default="W5_SCORER_DSN")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    dsn = os.environ.get(args.dsn_env)
    if not dsn:
        raise SystemExit(f"missing authenticated DSN environment variable: {args.dsn_env}")
    spec = ScoreSpec(
        suite=args.suite,
        edition=args.edition,
        package_sha256=args.package_sha256,
        public_sha256=args.public_sha256,
        sealed_sha256=args.sealed_sha256,
        commitment=args.commitment,
        frozen_roster=tuple(args.roster),
        iid_scenarios=args.iid_scenarios,
        sign_exchangeable=args.sign_exchangeable,
    )
    with connect(dsn, application_name="w5-sealed-scorer") as conn:
        result = score_from_custody(conn, spec)
    print(json.dumps(result.report, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

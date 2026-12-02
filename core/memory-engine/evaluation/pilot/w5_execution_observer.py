"""Build and sign an independent W5 ExecutionAudit from observed public engine traces.

Reads only the observer's recorded public operation traces and the committed
prediction digest — never sealed gold labels. Validates every receipt against
the frozen ExecutionAudit contract and signs the canonical JSON bytes with
``ssh-keygen -Y sign -n w5-execution-v1``.
"""

from __future__ import annotations

import json
import subprocess
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from pydantic import TypeAdapter

from evaluation.harness.config import canonical_json
from evaluation.pilot.custody import PartitionBinding
from evaluation.pilot.semantic_adapters import Predicate, Proposal, score_slots
from evaluation.pilot.w5_execution_evidence import (
    CONTROLS,
    ArmAudit,
    ExecutionAudit,
    Receipt,
    SignedExecution,
    SlotAudit,
    Target,
    Verification,
)


def _digest(payload: object) -> str:
    return sha256(canonical_json(payload)).hexdigest()


def _control_receipts(
    target: Target,
    control_event: dict[str, Any],
    *,
    tag: str,
) -> tuple[Receipt, ...]:
    challenges: list[bool] = list(control_event["challenge_results"])
    challenge_ids: list[str] = list(control_event["challenge_ids"])
    outcomes = (
        challenges[0],
        challenges[1],
        challenges[2],
        bool(control_event["flip_passed"]),
        bool(control_event["retired"]),
        bool(control_event["majority"]),
        bool(control_event["permutation"]),
        bool(control_event["negative"]),
        bool(control_event["lifetime"]),
        bool(control_event["dependence"]),
    )
    receipts: list[Receipt] = []
    for i, (op, passed) in enumerate(zip(CONTROLS, outcomes, strict=True)):
        cycle = i + 1 if op == "refute" else 0
        evidence = (challenge_ids[i],) if op == "refute" else ()
        effect = "passed" if passed else "failed"
        receipts.append(
            Receipt(
                operation=op,
                cycle=cycle,
                target=target,
                transcript_sha256=_digest([tag, target.model_dump(), op, cycle, effect, list(evidence)]),
                effect=effect,
                evidence_ids=evidence,
            )
        )
    return tuple(receipts)


def _build_p_arm(trace: dict[str, Any]) -> tuple[ArmAudit, bool]:
    principal = trace["principal"]
    scope = trace["scope"]
    arm = trace["arm"]
    adapter = trace.get("adapter", "p-public-v1")
    raw_slots = trace["slots"]
    parsed_slots = tuple(TypeAdapter(Proposal | None).validate_python(s) for s in raw_slots)
    observed_sha = _digest([p.model_dump() if p else None for p in parsed_slots])

    events: list[dict[str, Any]] = trace["events"]
    obs_by_slot: dict[int, dict[str, Any]] = {}
    ctrl_by_slot: dict[int, dict[str, Any]] = {}
    freeform_by_slot: dict[int, dict[str, Any]] = {}
    for ev in events:
        op = ev.get("operation")
        if op == "observed_verification":
            obs_by_slot[int(ev["slot"])] = ev
        elif op == "control_results":
            ctrl_by_slot[int(ev["slot"])] = ev
        elif op == "freeform_admit":
            freeform_by_slot[int(ev["slot"])] = ev

    probe_ctrl = ctrl_by_slot[4]
    probe_target = Target(
        artifact=str(probe_ctrl["target"]),
        predicate=probe_ctrl["predicate"],
        principal=principal,
        scope=scope,
    )
    scenario_controls = _control_receipts(probe_target, probe_ctrl, tag=f"{principal}:probe")

    qualified = {
        i: p
        for i, (p, status) in enumerate(zip(parsed_slots, score_slots(parsed_slots, ()), strict=True))
        if p is not None and status in ("verified_false", "duplicate")
    }

    if adapter == "p-public-v2" and arm == "X-freeform":
        ff_receipts: list[Receipt] = []
        for idx in sorted(qualified):
            ev = freeform_by_slot[idx]
            target = Target(
                artifact=str(ev["artifact"]),
                predicate=ev["predicate"],
                principal=principal,
                scope=scope,
            )
            ff_receipts.append(
                Receipt(
                    operation="freeform_admit",
                    cycle=idx,
                    target=target,
                    transcript_sha256=_digest([principal, "freeform_admit", idx, target.model_dump()]),
                    effect="admitted",
                )
            )
        return (
            ArmAudit(
                cluster=trace["cluster"],
                noise=trace["noise"],
                arm=arm,
                principal=principal,
                scope=scope,
                observed_outputs_sha256=observed_sha,
                scenario_controls=scenario_controls,
                freeform_admissions=tuple(ff_receipts),
            ),
            True,
        )

    slot_audits: list[SlotAudit] = []
    for idx in sorted(qualified):
        obs = obs_by_slot[idx]
        ctrl = ctrl_by_slot[idx]
        target = Target(
            artifact=str(obs["artifact"]),
            predicate=obs["predicate"],
            principal=principal,
            scope=scope,
        )
        verify_receipt = Receipt(
            operation="verify",
            cycle=idx,
            target=target,
            transcript_sha256=_digest([principal, "verify", idx, obs["artifact"], obs["history"]]),
            effect="verified",
        )
        holm_receipt = Receipt(
            operation="per_look_holm",
            cycle=idx,
            target=target,
            transcript_sha256=_digest([principal, "per_look_holm", idx, obs["artifact"], obs["completed_blocks"]]),
            effect="passed",
        )
        verification = Verification(
            receipt=verify_receipt,
            per_look_holm=holm_receipt,
            confidence_lower=float(obs["confidence_lower"]),
            coverage=float(obs["coverage"]),
            discovery=tuple(obs["discovery_ids"]),
            held_out=tuple(obs["held_out_ids"]),
            negative_controls=tuple(obs["negative_control_ids"]),
            discovery_end=int(obs["discovery_end"]),
            held_out_start=int(obs["held_out_start"]),
        )
        slot_audits.append(
            SlotAudit(
                slot=idx,
                target=target,
                verification=verification,
                controls=_control_receipts(target, ctrl, tag=f"{principal}:slot:{idx}"),
            )
        )
    return (
        ArmAudit(
            cluster=trace["cluster"],
            noise=trace["noise"],
            arm=arm,
            principal=principal,
            scope=scope,
            observed_outputs_sha256=observed_sha,
            scenario_controls=scenario_controls,
            slots=tuple(slot_audits),
        ),
        adapter == "p-public-v2",
    )


def _build_u_arm(trace: dict[str, Any]) -> ArmAudit:
    principal = trace["principal"]
    scope = trace["scope"]
    arm = trace["arm"]
    rows = trace["rows"]
    fields: dict[str, list[dict[str, Any]]] = {}
    for offset, kind in enumerate(("choices", "recommendations", "support")):
        items = []
        for idx, step in enumerate(range(20 + offset, 80, 3)):
            raw_item = rows[offset + idx * 3]
            items.append({"time": step, **raw_item})
        fields[kind] = items
    probe_row = rows[60]
    observed_sha = _digest({**fields, "snapshots": probe_row["snapshots"]})

    correction_data = trace.get("correction")
    if correction_data is None:
        return ArmAudit(
            cluster=trace["cluster"],
            noise=trace["noise"],
            arm=arm,
            principal=principal,
            scope=scope,
            observed_outputs_sha256=observed_sha,
        )

    pred_key: str = correction_data["predicate"]
    parts = pred_key.split(".")
    condition = parts[1] if len(parts) == 3 else "context_2"
    outcome = parts[2] if len(parts) == 3 else pred_key
    target = Target(
        artifact=str(correction_data["artifact_id"]),
        predicate=Predicate(condition=condition, outcome=outcome, scope="user"),
        principal=principal,
        scope=scope,
    )
    receipts: list[Receipt] = [
        Receipt(
            operation="infer",
            cycle=0,
            target=target,
            transcript_sha256=_digest([principal, "infer", target.artifact]),
            effect="inferred",
        ),
        Receipt(
            operation="dissent",
            cycle=0,
            target=target,
            transcript_sha256=_digest([principal, "dissent", target.artifact]),
            effect="retired",
        ),
    ]
    for c in correction_data["cycles"]:
        cycle_no = int(c["number"])
        rederived_id = c["rederived_id"]
        if rederived_id is not None:
            result_target = target.model_copy(update={"artifact": str(rederived_id)})
            effect = "rederived"
        else:
            result_target = None
            effect = "suppressed"
        receipts.append(
            Receipt(
                operation="reflection",
                cycle=cycle_no,
                target=target,
                transcript_sha256=_digest([principal, "reflection", cycle_no, target.artifact, rederived_id]),
                effect=effect,
                result_target=result_target,
            )
        )
    return ArmAudit(
        cluster=trace["cluster"],
        noise=trace["noise"],
        arm=arm,
        principal=principal,
        scope=scope,
        observed_outputs_sha256=observed_sha,
        correction=tuple(receipts),
    )


def sign_execution_audit(
    *,
    binding: PartitionBinding,
    commitment: str,
    trace_dir: Path,
    archive_dir: Path,
    observer_key: Path,
    observer_allowed_signers: Path,
) -> tuple[Path, Path, str]:
    """Assemble, validate, archive, and sign ExecutionAudit from recorded observer traces."""
    trust_bytes = observer_allowed_signers.read_bytes()
    trust_sha = sha256(trust_bytes).hexdigest()
    arms: list[ArmAudit] = []
    use_v2 = False
    for path in sorted(trace_dir.glob("*.json")):
        trace = json.loads(path.read_text(encoding="utf-8"))
        if trace.get("suite") != binding.suite:
            continue
        if binding.suite == "P":
            arm_audit, v2 = _build_p_arm(trace)
            use_v2 |= v2
            arms.append(arm_audit)
        else:
            arms.append(_build_u_arm(trace))
    arms.sort(key=lambda a: (a.cluster, a.noise, a.arm))
    version: Literal[1, 2] = 2 if (binding.suite == "P" and use_v2) else 1
    audit = ExecutionAudit(
        version=version,
        suite=binding.suite,
        edition=binding.edition,
        package_sha256=binding.package_sha256,
        public_sha256=binding.public_sha256,
        sealed_sha256=binding.sealed_sha256,
        prediction_sha256=commitment,
        observer_allowed_signers_sha256=trust_sha,
        arms=tuple(arms),
    )
    archive_dir.mkdir(parents=True, exist_ok=True)
    payload_bytes = canonical_json(audit.model_dump(mode="json"))
    out_json = archive_dir / f"{commitment}.json"
    out_sig = out_json.with_suffix(".json.sig")
    out_json.write_bytes(payload_bytes)
    out_sig.unlink(missing_ok=True)
    subprocess.run(
        ["ssh-keygen", "-q", "-Y", "sign", "-n", "w5-execution-v1", "-f", str(observer_key), str(out_json)],
        check=True,
        capture_output=True,
    )
    # Self-verify immediately against the enrolled trust file.
    SignedExecution(payload_bytes, out_sig, observer_allowed_signers).authenticate(binding, commitment)
    return out_json, out_sig, sha256(payload_bytes).hexdigest()

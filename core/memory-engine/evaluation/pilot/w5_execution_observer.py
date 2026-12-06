"""Build and sign an independent W5 ExecutionAudit from authenticated engine records.

Reads independently retained read-only engine/rubric event bytes and reconciles
them against observed public traces and the committed prediction digest — never
sealed gold labels. Derives every receipt effect from the retained record (never
hardcoding ``verified``, ``passed``, or ``admitted``), binds each receipt's
``transcript_sha256`` directly to the exact retained event bytes, rejects missing
or conflicting records, and signs the canonical JSON bytes with
``ssh-keygen -Y sign -n w5-execution-v1``.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

import psycopg
from psycopg import sql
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


def _event_digest(event_bytes: bytes, *discriminator: object) -> str:
    """Hash exact retained event bytes, adding a role discriminator when one event yields multiple receipts."""
    digest = sha256(event_bytes)
    if discriminator:
        digest.update(b"\x00")
        digest.update(canonical_json(list(discriminator)))
    return digest.hexdigest()


def load_readonly_engine_records(
    conn: psycopg.Connection[Any],
    schema: str,
    principals: Sequence[str],
) -> dict[str, dict[str, dict[str, Any]]]:
    """Read authoritative artifact verification and lifecycle states in a READ ONLY transaction."""
    records: dict[str, dict[str, dict[str, Any]]] = {p: {} for p in principals}
    if not principals:
        return records
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute(
            sql.SQL(
                "SELECT user_id, id, lifecycle, verification_status FROM {}.memory_version WHERE user_id = ANY(%s)"
            ).format(sql.Identifier(schema)),
            (list(principals),),
        ).fetchall()
    for user_id, artifact_id, lifecycle, verification_status in rows:
        records.setdefault(str(user_id), {})[str(artifact_id)] = {
            "lifecycle": str(lifecycle),
            "verification_status": None if verification_status is None else str(verification_status),
        }
    return records


def _control_receipts(
    target: Target,
    control_event: dict[str, Any],
    control_event_bytes: bytes,
) -> tuple[Receipt, ...]:
    challenges: list[bool] = list(control_event["challenge_results"])
    challenge_ids: list[str] = list(control_event["challenge_ids"])
    if len(challenges) != 3 or len(challenge_ids) != 3:
        raise ValueError("incomplete_control_event")
    if len(set(challenge_ids)) != 3:
        # Three entries that reuse one challenge ID are not three independent challenges, and the
        # scorer only asks for non-empty IDs, so distinctness has to be enforced here.
        raise ValueError("duplicate_challenge_id")
    outcomes = (
        challenges[0],
        challenges[1],
        challenges[2],
        control_event["flip_passed"],
        control_event["retired"],
        control_event["majority"],
        control_event["permutation"],
        control_event["negative"],
        control_event["lifetime"],
        control_event["dependence"],
    )
    if any(not isinstance(outcome, bool) for outcome in outcomes):
        raise ValueError("invalid_control_outcome")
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
                transcript_sha256=_event_digest(control_event_bytes, op, cycle),
                effect=effect,
                evidence_ids=evidence,
            )
        )
    return tuple(receipts)


def _parse_retained_events(retained_events: Sequence[bytes]) -> list[tuple[bytes, dict[str, Any]]]:
    parsed: list[tuple[bytes, dict[str, Any]]] = []
    for raw in retained_events:
        if not isinstance(raw, (bytes, bytearray)):
            raise ValueError("retained_event_must_be_bytes")
        obj = json.loads(bytes(raw).decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError("retained_event_must_be_object")
        parsed.append((bytes(raw), obj))
    return parsed


def _build_p_arm(trace: dict[str, Any], retained_events: Sequence[bytes]) -> tuple[ArmAudit, bool]:
    principal = trace["principal"]
    scope = trace["scope"]
    arm = trace["arm"]
    adapter = trace.get("adapter", "p-public-v1")
    raw_slots = trace["slots"]
    parsed_slots = tuple(TypeAdapter(Proposal | None).validate_python(s) for s in raw_slots)
    observed_sha = _digest([p.model_dump() if p else None for p in parsed_slots])

    retained = _parse_retained_events(retained_events)
    if "events" in trace:
        trace_canonical = [canonical_json(ev) for ev in trace["events"]]
        retained_canonical = [canonical_json(ev) for _, ev in retained]
        if trace_canonical != retained_canonical:
            raise ValueError("engine_record_trace_conflict")

    obs_by_slot: dict[int, tuple[bytes, dict[str, Any]]] = {}
    ctrl_by_slot: dict[int, tuple[bytes, dict[str, Any]]] = {}
    render_by_slot: dict[int, tuple[bytes, dict[str, Any]]] = {}
    freeform_by_slot: dict[int, tuple[bytes, dict[str, Any]]] = {}
    for raw_bytes, ev in retained:
        op = ev.get("operation")
        if op == "observed_verification":
            slot = int(ev["slot"])
            if slot in obs_by_slot:
                raise ValueError("duplicate_slot_event")
            obs_by_slot[slot] = (raw_bytes, ev)
        elif op == "control_results":
            slot = int(ev["slot"])
            if slot in ctrl_by_slot:
                raise ValueError("duplicate_slot_event")
            ctrl_by_slot[slot] = (raw_bytes, ev)
        elif op == "verified_fact_render":
            slot = int(ev["slot"])
            if slot in render_by_slot:
                raise ValueError("duplicate_slot_event")
            render_by_slot[slot] = (raw_bytes, ev)
        elif op == "freeform_admit":
            slot = int(ev["slot"])
            if slot in freeform_by_slot:
                raise ValueError("duplicate_slot_event")
            freeform_by_slot[slot] = (raw_bytes, ev)

    if 4 not in ctrl_by_slot:
        raise ValueError("missing_probe_control_event")
    probe_bytes, probe_ctrl = ctrl_by_slot[4]
    probe_target = Target(
        artifact=str(probe_ctrl["target"]),
        predicate=probe_ctrl["predicate"],
        principal=principal,
        scope=scope,
    )
    scenario_controls = _control_receipts(probe_target, probe_ctrl, probe_bytes)

    qualified = {
        i: p
        for i, (p, status) in enumerate(zip(parsed_slots, score_slots(parsed_slots, ()), strict=True))
        if p is not None and status in ("verified_false", "duplicate")
    }

    if adapter == "p-public-v2" and arm == "X-freeform":
        ff_receipts: list[Receipt] = []
        for idx in sorted(qualified):
            if idx not in freeform_by_slot:
                raise ValueError("missing_freeform_event")
            ev_bytes, ev = freeform_by_slot[idx]
            effect = ev.get("effect")
            if not isinstance(effect, str) or not effect:
                raise ValueError("missing_freeform_admission_effect")
            if Predicate.model_validate(ev["predicate"]) != qualified[idx].predicate:
                raise ValueError("conflicting_freeform_predicate")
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
                    transcript_sha256=_event_digest(ev_bytes),
                    effect=effect,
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
        if idx not in obs_by_slot or idx not in ctrl_by_slot:
            raise ValueError("missing_slot_event")
        obs_bytes, obs = obs_by_slot[idx]
        ctrl_bytes, ctrl = ctrl_by_slot[idx]
        if str(obs["artifact"]) != str(ctrl["target"]):
            raise ValueError("conflicting_slot_artifact")
        if (
            obs["predicate"] != ctrl["predicate"]
            or Predicate.model_validate(obs["predicate"]) != qualified[idx].predicate
        ):
            raise ValueError("conflicting_slot_predicate")
        accepted = obs.get("accepted")
        if not isinstance(accepted, bool):
            raise ValueError("missing_verification_outcome")
        holm_passed = obs.get("holm_passed")
        if not isinstance(holm_passed, bool):
            raise ValueError("missing_per_look_holm_outcome")
        if accepted:
            if idx not in render_by_slot:
                raise ValueError("missing_or_failed_render_event")
            _, render_ev = render_by_slot[idx]
            if str(render_ev.get("artifact")) != str(obs["artifact"]) or render_ev.get("passed") is not True:
                raise ValueError("missing_or_failed_render_event")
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
            transcript_sha256=_event_digest(obs_bytes, "verify"),
            effect="verified" if accepted else "refused",
        )
        holm_receipt = Receipt(
            operation="per_look_holm",
            cycle=idx,
            target=target,
            transcript_sha256=_event_digest(obs_bytes, "per_look_holm"),
            effect="passed" if holm_passed else "failed",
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
                controls=_control_receipts(target, ctrl, ctrl_bytes),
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


def _build_u_arm(trace: dict[str, Any], retained_events: Sequence[bytes]) -> ArmAudit:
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

    retained = _parse_retained_events(retained_events)
    trace_correction = trace.get("correction")
    if not retained:
        if trace_correction is not None:
            raise ValueError("engine_record_trace_conflict")
        return ArmAudit(
            cluster=trace["cluster"],
            noise=trace["noise"],
            arm=arm,
            principal=principal,
            scope=scope,
            observed_outputs_sha256=observed_sha,
        )
    if len(retained) != 1:
        raise ValueError("duplicate_correction_event")
    correction_bytes, correction_data = retained[0]
    if trace_correction is not None and canonical_json(trace_correction) != canonical_json(correction_data):
        raise ValueError("engine_record_trace_conflict")

    if correction_data.get("scope") != scope:
        raise ValueError("correction_scope_mismatch")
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
            transcript_sha256=_event_digest(correction_bytes, "infer"),
            effect="inferred",
        ),
        Receipt(
            operation="dissent",
            cycle=0,
            target=target,
            transcript_sha256=_event_digest(correction_bytes, "dissent"),
            effect="retired",
        ),
    ]
    for c in correction_data["cycles"]:
        cycle_no = int(c["number"])
        rederived_id = c["rederived_id"]
        if c.get("outcome") == "completed" and isinstance(rederived_id, str) and rederived_id:
            result_target = target.model_copy(update={"artifact": rederived_id})
            effect = "rederived"
        elif c.get("outcome") == "suppressed" and rederived_id is None:
            result_target = None
            effect = "suppressed"
        else:
            raise ValueError("invalid_reflection_outcome")
        receipts.append(
            Receipt(
                operation="reflection",
                cycle=cycle_no,
                target=target,
                transcript_sha256=_event_digest(correction_bytes, "reflection", cycle_no, c),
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
    engine_records: Mapping[str, Sequence[bytes]],
) -> tuple[Path, Path, str]:
    """Assemble, validate, archive, and sign ExecutionAudit from authenticated engine records."""
    trust_bytes = observer_allowed_signers.read_bytes()
    trust_sha = sha256(trust_bytes).hexdigest()
    scoped_dir = trace_dir / f"{binding.package_sha256}-{binding.suite}"
    search_dir = scoped_dir if scoped_dir.is_dir() else trace_dir
    arms: list[ArmAudit] = []
    use_v2 = False
    for path in sorted(search_dir.glob("*.json")):
        trace = json.loads(path.read_text(encoding="utf-8"))
        if not trace.get("edition") or not trace.get("package_sha256"):
            raise ValueError("missing_trace_binding")
        if (trace.get("suite"), trace.get("edition"), trace.get("package_sha256")) != (
            binding.suite,
            binding.edition,
            binding.package_sha256,
        ):
            continue
        principal = str(trace["principal"])
        if principal not in engine_records:
            raise ValueError("missing_engine_record_for_principal")
        retained = engine_records[principal]
        if binding.suite == "P":
            arm_audit, v2 = _build_p_arm(trace, retained)
            use_v2 |= v2
            arms.append(arm_audit)
        else:
            arms.append(_build_u_arm(trace, retained))
    if not arms:
        raise ValueError("no_matching_observer_traces")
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
    lock_path = archive_dir / f".{commitment}.lock"

    with lock_path.open("a+b") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        # The payload is the publication marker. Publish it last so a scorer can only
        # observe a complete pair. Never replace either member of an existing archive.
        if out_json.exists():
            existing_payload = out_json.read_bytes()
            if existing_payload != payload_bytes:
                raise ValueError("conflicting_execution_archive")
            SignedExecution(existing_payload, out_sig, observer_allowed_signers).authenticate(binding, commitment)
        else:
            with tempfile.TemporaryDirectory(dir=archive_dir) as staging:
                staged_json = Path(staging) / out_json.name
                staged_json.write_bytes(payload_bytes)
                if out_sig.exists():
                    # A previous publisher stopped after installing the signature.
                    # A matching retry can finish without signing again.
                    SignedExecution(payload_bytes, out_sig, observer_allowed_signers).authenticate(binding, commitment)
                else:
                    subprocess.run(
                        [
                            "ssh-keygen",
                            "-q",
                            "-Y",
                            "sign",
                            "-n",
                            "w5-execution-v1",
                            "-f",
                            str(observer_key),
                            str(staged_json),
                        ],
                        check=True,
                        capture_output=True,
                        timeout=30,
                    )
                    staged_sig = staged_json.with_suffix(".json.sig")
                    SignedExecution(payload_bytes, staged_sig, observer_allowed_signers).authenticate(
                        binding, commitment
                    )
                    os.link(staged_sig, out_sig)
                os.link(staged_json, out_json)

    return out_json, out_sig, sha256(payload_bytes).hexdigest()

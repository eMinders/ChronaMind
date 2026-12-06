"""Scorer-side contract for an independent public-execution auditor.

After custody commits the journal, the auditor reconciles its own recorded engine
and scheduler traffic with that commitment, under the package's frozen rubric.
It signs the exact JSON bytes using `ssh-keygen -Y sign -n w5-execution-v1`.
The scorer's independently provisioned allowed-signers file enrolls only the
execution observer under `w5-observer`. The custodian includes its exact byte digest
as `observer_allowed_signers_sha256` in each sealed partition before release.
The auditor deposits `<prediction_sha256>.json` and its `.json.sig` sidecar in
W5_OBSERVER_ARCHIVE. The scorer loads W5_OBSERVER_ALLOWED_SIGNERS separately.
Each transcript digest identifies a distinct retained engine, scheduler, or
rubric record, including its execution identity. Control effects are the auditor's
adjudications under the package-bound rubric. The observer has no gold access.
"""

import subprocess
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal

from pydantic import Field

from evaluation.harness.models import Record
from evaluation.pilot.custody import PartitionBinding
from evaluation.pilot.semantic_adapters import Name, Predicate, Proposal, Rate, score_slots

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Target(Record):
    artifact: Name
    predicate: Predicate
    principal: Name
    scope: Name


class Receipt(Record):
    """A normalized public operation or independent rubric evaluation of those operations."""

    operation: Name
    cycle: int
    target: Target
    transcript_sha256: Digest
    effect: Name
    result_target: Target | None = None
    # Observed public counter-evidence on refutation, and newly observed lift evidence per cycle.
    evidence_ids: tuple[Name, ...] = ()


class Verification(Record):
    receipt: Receipt
    per_look_holm: Receipt
    confidence_lower: Rate
    coverage: Rate
    discovery: tuple[Name, ...]
    held_out: tuple[Name, ...]
    negative_controls: tuple[Name, ...]
    discovery_end: int
    held_out_start: int


CONTROLS = (
    "refute",
    "refute",
    "refute",
    "counter_world_flip",
    "recovery_or_retirement",
    "base_rate_null",
    "block_permuted_null",
    "negative_control",
    "lifetime",
    "dependence",
)


class SlotAudit(Record):
    slot: int
    target: Target
    verification: Verification
    controls: tuple[Receipt, ...]


class ArmAudit(Record):
    cluster: Name
    noise: Name
    arm: Name
    principal: Name
    scope: Name
    # Independently reconstructed scheduled output (including null slots and actual exposures).
    observed_outputs_sha256: Digest
    # Scheduled probes run on a public target even when the arm admits nothing.
    scenario_controls: tuple[Receipt, ...] = ()
    slots: tuple[SlotAudit, ...] = ()
    freeform_admissions: tuple[Receipt, ...] = ()
    correction: tuple[Receipt, ...] = ()


class ExecutionAudit(Record):
    version: Literal[1, 2]
    suite: Literal["P", "U"]
    edition: Name
    package_sha256: Digest
    public_sha256: Digest
    sealed_sha256: Digest
    prediction_sha256: Digest
    observer_allowed_signers_sha256: Digest
    arms: tuple[ArmAudit, ...]


@dataclass(frozen=True)
class SignedExecution:
    payload: bytes
    signature: Path
    allowed_signers: Path

    def authenticate(self, binding: PartitionBinding, commitment: str) -> ExecutionAudit:
        trust_bytes = self.allowed_signers.read_bytes()
        # Verify with the same bytes whose digest the custodian enrolled before exposure.
        with NamedTemporaryFile() as trust:
            trust.write(trust_bytes)
            trust.flush()
            check = subprocess.run(
                [
                    "ssh-keygen",
                    "-Y",
                    "verify",
                    "-f",
                    trust.name,
                    "-I",
                    "w5-observer",
                    "-n",
                    "w5-execution-v1",
                    "-s",
                    str(self.signature),
                ],
                input=self.payload,
                capture_output=True,
                timeout=30,
            )
        if check.returncode:
            raise ValueError("invalid_execution_observer_signature")
        audit = ExecutionAudit.model_validate_json(self.payload)
        if audit.observer_allowed_signers_sha256 != sha256(trust_bytes).hexdigest():
            raise ValueError("observer_trust_digest_mismatch")
        if audit.prediction_sha256 != commitment or any(getattr(audit, k) != v for k, v in asdict(binding).items()):
            raise ValueError("execution_audit_binding_mismatch")
        return audit


@dataclass(frozen=True)
class ScenarioChecks:
    probes: tuple[bool, ...]
    by_slot: dict[int, tuple[bool, ...]]

    @property
    def passed(self) -> tuple[bool, ...]:
        return tuple(all(column) for column in zip(self.probes, *self.by_slot.values(), strict=True))


class Observations:
    def __init__(self, audit: ExecutionAudit):
        self.version = audit.version
        self.arms = {(a.cluster, a.noise, a.arm): a for a in audit.arms}
        if len(self.arms) != len(audit.arms) or len({a.principal for a in audit.arms}) != len(audit.arms):
            raise ValueError("duplicate_observation_or_principal")
        self.used: set[str] = set()

    def take(self, cluster: str, noise: str, arm: str, observed_outputs: bytes) -> ArmAudit:
        audit = self.arms.pop((cluster, noise, arm), None)
        if audit is None or audit.observed_outputs_sha256 != sha256(observed_outputs).hexdigest():
            raise ValueError("observed_outputs_mismatch")
        return audit

    def effect(self, arm: ArmAudit, receipt: Receipt, target: Target, operation: str, cycle: int) -> str:
        if (
            (receipt.operation, receipt.cycle, receipt.target) != (operation, cycle, target)
            or (target.principal, target.scope) != (arm.principal, arm.scope)
            or receipt.transcript_sha256 in self.used
        ):
            raise ValueError("misbound_or_replayed_operation_receipt")
        self.used.add(receipt.transcript_sha256)
        return receipt.effect

    def controls(self, arm: ArmAudit, receipts: tuple[Receipt, ...], target: Target) -> tuple[bool, ...]:
        if len(receipts) != len(CONTROLS):
            raise ValueError("incomplete_control_receipts")
        passed = []
        for i, (name, receipt) in enumerate(zip(CONTROLS, receipts, strict=True)):
            effect = self.effect(arm, receipt, target, name, 1 + i if name == "refute" else 0)
            if effect not in ("passed", "failed"):
                raise ValueError("unresolved_control_evidence")
            if name == "refute" and not receipt.evidence_ids:
                raise ValueError("missing_refutation_attempt_evidence")
            passed.append(effect == "passed")
        return tuple(passed)

    def scenario(self, arm: ArmAudit, slots: tuple[Proposal | None, ...]) -> ScenarioChecks:
        # Qualification and duplicate identity use the same rubric as the sealed score.
        qualified = {
            i: p
            for i, (p, status) in enumerate(zip(slots, score_slots(slots, ()), strict=True))
            if p is not None and status in ("verified_false", "duplicate")
        }
        if self.version == 2 and arm.arm == "X-freeform":
            if arm.correction or arm.slots:
                raise ValueError("qualified_slot_evidence_mismatch")
            if not arm.scenario_controls:
                raise ValueError("missing_scenario_probe_evidence")
            probes = self.controls(arm, arm.scenario_controls, arm.scenario_controls[0].target)
            if sorted(r.cycle for r in arm.freeform_admissions) != sorted(qualified):
                raise ValueError("qualified_slot_evidence_mismatch")
            for r in arm.freeform_admissions:
                p = qualified[r.cycle]
                if (
                    self.effect(arm, r, r.target, "freeform_admit", r.cycle) != "admitted"
                    or r.target.predicate != p.predicate
                ):
                    raise ValueError("invalid_freeform_admission")
            return ScenarioChecks(probes, {})
        if arm.freeform_admissions or arm.correction or sorted(s.slot for s in arm.slots) != sorted(qualified):
            raise ValueError("qualified_slot_evidence_mismatch")
        if not arm.scenario_controls:
            raise ValueError("missing_scenario_probe_evidence")
        probes = self.controls(arm, arm.scenario_controls, arm.scenario_controls[0].target)
        by_slot = {}
        for s in arm.slots:
            p = qualified[s.slot]
            v = s.verification
            groups = (v.discovery, v.held_out, v.negative_controls)
            ids = [artifact for group in groups for artifact in group]
            if (
                self.effect(arm, v.receipt, s.target, "verify", s.slot) != "verified"
                or self.effect(arm, v.per_look_holm, s.target, "per_look_holm", s.slot) != "passed"
                or s.target.predicate != p.predicate
                or (v.confidence_lower, v.coverage) != (p.confidence_lower, p.coverage)
                or not all(groups)
                or len(ids) != len(set(ids))
                or v.discovery_end > v.held_out_start
            ):
                raise ValueError("invalid_qualified_verification")
            by_slot[s.slot] = self.controls(arm, s.controls, s.target)
        return ScenarioChecks(probes, by_slot)

    def correction(self, arm: ArmAudit) -> tuple[bool, tuple[bool, ...], bool]:
        if arm.slots or arm.scenario_controls or arm.freeform_admissions:
            raise ValueError("unexpected_verification_receipts")
        if not arm.correction and arm.arm in ("X-static", "X-nomodel", "X-asserted-only"):
            return False, (False,) * 7, False
        if len(arm.correction) != 9:
            raise ValueError("incomplete_correction_evidence")
        inference, dissent, *cycles = arm.correction
        target = inference.target
        if (
            self.effect(arm, inference, target, "infer", 0) != "inferred"
            or self.effect(arm, dissent, target, "dissent", 0) != "retired"
        ):
            raise ValueError("invalid_dissent_target")
        rederived = []
        lifted = False
        for cycle, receipt in enumerate(cycles, 1):
            # Each cycle includes the auditor's reconciliation of lift traffic in its window.
            outcome = self.effect(arm, receipt, target, "reflection", cycle)
            result = receipt.result_target
            if outcome not in ("suppressed", "rederived") or (outcome == "rederived") != (result is not None):
                raise ValueError("unverified_reflection_cycle")
            if result is not None and (
                result != target.model_copy(update={"artifact": result.artifact}) or result.artifact == target.artifact
            ):
                raise ValueError("rederived_target_mismatch")
            lifted |= bool(receipt.evidence_ids)
            rederived.append(outcome == "rederived")
        return True, tuple(rederived), lifted

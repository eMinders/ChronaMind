"""Check only the unsigned pre-W5 review record and its local evidence bytes."""

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RECORD = ROOT / "evaluation/pilot/unsigned_review.json"
EVIDENCE = (
    "evaluation/pilot/OWN_P_CONFIRMATORY_CLAIM.md",
    "evaluation/pilot/engineering_smoke.json",
    "evaluation/pilot/dev_evidence/suite_d_dev_D13.json",
    "tests/integration/report.md",
    "tests/integration/j7-evidence.md",
    "evaluation/pilot/ISSUE_343_DISPOSITION.md",
    "evaluation/pilot/PRE_W5_INTERNAL_REVIEW.md",
    "evaluation/pilot/PDP-1_PROTOCOL.md",
    "evaluation/pilot/OWN_P_QUARANTINE.md",
    "evaluation/pilot/pdp1_measurements.json",
    "evaluation/pilot/DEVELOPMENT_SCOPE_FREEZE.json",
    "evaluation/pilot/README.md",
    "evaluation/pilot/PARAMETERS.md",
)
REVIEW_STATE = {
    "kind": "RL-100/pre-W5/unsigned-review-v1",
    "eligibility": "own_p_quarantined_pending_future_protocol",
    "j7": "internal_self_review_complete_external_review_not_claimed",
    "j8": "pdp1_complete_registered_measurements_not_claimed",
    "g5": "confirmatory_scope_retired_pending_new_authorization",
}


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate review field")
    return fields


def validate_review(data: bytes) -> None:
    """Reject unrecognised states, signed-envelope fields and stale evidence references."""
    record = json.loads(data, object_pairs_hook=_unique_fields)
    if not isinstance(record, dict) or record.keys() != REVIEW_STATE.keys() | {"evidence_sha256"}:
        raise ValueError("invalid unsigned review fields")
    if any(record[key] != value for key, value in REVIEW_STATE.items()):
        raise ValueError("invalid unsigned review state")
    hashes = record["evidence_sha256"]
    if not isinstance(hashes, dict) or hashes.keys() != set(EVIDENCE):
        raise ValueError("invalid unsigned review evidence list")
    for name in EVIDENCE:
        path = ROOT / name
        if path.resolve() != path or hashlib.sha256(path.read_bytes()).hexdigest() != hashes[name]:
            raise ValueError(f"unsigned review evidence mismatch: {name}")


if __name__ == "__main__":
    validate_review(RECORD.read_bytes())
    print("Unsigned development review validated. own_P remains quarantined under #343.")

"""Check only the unsigned pre-W5 review record and its local evidence bytes."""

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RECORD = ROOT / "evaluation/pilot/unsigned_review.json"
EVIDENCE = (
    "evaluation/pilot/OWN_P_CONFIRMATORY_CLAIM.md",
    "evaluation/pilot/PARAMETERS.md",
    "evaluation/pilot/engineering_smoke.json",
    "evaluation/pilot/dev_evidence/suite_d_dev_D13.json",
    "tests/integration/report.md",
    "tests/integration/j7-evidence.md",
    "evaluation/pilot/PRE_W5_INTERNAL_REVIEW.md",
)
REVIEW_STATE = {
    "kind": "RL-100/pre-W5/unsigned-review-v1",
    "eligibility": "hold_pending_343_disposition",
    "j7": "technical_evidence_pending_required_co_review",
    "j8": "d13_development_evidence_remaining_measurements_pending",
    "g5": "proposed_protocol_pending_methodology_review",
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
    print("Unsigned technical review validated. Confirmatory eligibility remains on hold (#343).")

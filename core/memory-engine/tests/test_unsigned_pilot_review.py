"""The review package binds technical evidence and has no signed-envelope semantics."""

import json

import pytest
from pydantic import ValidationError

from evaluation.harness.guard import PilotFreeze
from evaluation.pilot.review import RECORD, validate_review


def test_review_record_validates_and_signed_envelope_rejects_it() -> None:
    data = RECORD.read_bytes()
    validate_review(data)
    with pytest.raises(ValidationError):
        PilotFreeze.model_validate_json(data)


@pytest.mark.parametrize(
    ("key", "value"),
    [("signatures", []), ("eligibility", "approved"), ("j8", "frozen"), ("evidence_sha256", {"../other": "0" * 64})],
)
def test_review_rejects_unapproved_fields_states_and_paths(key: str, value: object) -> None:
    record = json.loads(RECORD.read_bytes())
    record[key] = value
    with pytest.raises(ValueError):
        validate_review(json.dumps(record).encode())


def test_review_rejects_stale_evidence_bytes_and_ambiguous_fields() -> None:
    record = json.loads(RECORD.read_bytes())
    record["evidence_sha256"]["evaluation/pilot/PARAMETERS.md"] = "0" * 64
    with pytest.raises(ValueError, match="evidence mismatch"):
        validate_review(json.dumps(record).encode())
    with pytest.raises(ValueError, match="duplicate review field"):
        validate_review(b'{"kind":0,"kind":1}')

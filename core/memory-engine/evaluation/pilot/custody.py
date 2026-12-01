"""Preparation custody boundary for the prospective W5 rehearsal.

This module contains no study data or execution adapter.  It models the three
state transitions that a custody database must enforce before a scorer can see
sealed labels: one claim per suite/edition, one durable prediction commit, and
scorer access only after that commit.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Suite = Literal["P", "U"]


class AttemptKey(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    suite: Suite
    edition: str = Field(min_length=1)


class PredictionCommit(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    prediction_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    row_count: int = Field(ge=1)
    committed_at: datetime


class ScorerCapability(BaseModel):
    """Opaque release record for an independently operated scorer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    suite: Suite
    edition: str = Field(min_length=1)
    attempt_id: str = Field(min_length=1)
    issued_at: datetime
    audience: Literal["independent_scorer"] = "independent_scorer"


class CustodyError(RuntimeError):
    """A fail-closed custody transition refusal."""


@dataclass
class _Attempt:
    key: AttemptKey
    attempt_id: str
    operator: str
    host: str
    claimed_at: datetime
    committed: PredictionCommit | None = None


class InMemoryCustody:
    """Deterministic rehearsal double for the custody SQL contract.

    The double deliberately keeps all state in the process.  It is suitable for
    synthetic tests of ordering and idempotency only.  Cross-host guarantees in
    deployment come from the unique constraint and transaction in
    ``w5_custody.sql``.
    """

    def __init__(self) -> None:
        self._attempts: dict[AttemptKey, _Attempt] = {}
        self._predictions: dict[str, bytes] = {}

    def claim(self, key: AttemptKey, *, attempt_id: str, operator: str, host: str) -> str:
        if not attempt_id or not operator or not host:
            raise CustodyError("claim_identity_required")
        if key in self._attempts:
            raise CustodyError("edition_already_claimed")
        self._attempts[key] = _Attempt(
            key=key,
            attempt_id=attempt_id,
            operator=operator,
            host=host,
            claimed_at=datetime.now(UTC),
        )
        return attempt_id

    def commit_predictions(self, key: AttemptKey, *, payload: bytes, row_count: int) -> PredictionCommit:
        attempt = self._attempt(key)
        if attempt.committed is not None:
            raise CustodyError("predictions_already_committed")
        if not payload or row_count < 1:
            raise CustodyError("prediction_commit_requires_rows")
        digest = sha256(payload).hexdigest()
        commit = PredictionCommit(
            prediction_sha256=digest,
            row_count=row_count,
            committed_at=datetime.now(UTC),
        )
        self._predictions[attempt.attempt_id] = payload
        attempt.committed = commit
        return commit

    def issue_scorer_capability(self, key: AttemptKey) -> ScorerCapability:
        attempt = self._attempt(key)
        if attempt.committed is None:
            raise CustodyError("prediction_commit_required_before_scorer_access")
        return ScorerCapability(
            suite=key.suite,
            edition=key.edition,
            attempt_id=attempt.attempt_id,
            issued_at=datetime.now(UTC),
        )

    def read_predictions(self, capability: ScorerCapability) -> bytes:
        if capability.audience != "independent_scorer":
            raise CustodyError("independent_scorer_capability_required")
        try:
            return self._predictions[capability.attempt_id]
        except KeyError as exc:
            raise CustodyError("prediction_commit_missing") from exc

    def _attempt(self, key: AttemptKey) -> _Attempt:
        try:
            return self._attempts[key]
        except KeyError as exc:
            raise CustodyError("edition_not_claimed") from exc


CLAIM_ATTEMPT_SQL = """
INSERT INTO w5_pilot.attempt (suite, edition, attempt_id, operator_id, host_id)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (suite, edition) DO NOTHING
RETURNING attempt_id
""".strip()

COMMIT_PREDICTIONS_SQL = """
WITH inserted AS (
    INSERT INTO w5_pilot.prediction (attempt_id, ordinal, payload)
    SELECT %s, row_number, payload
    FROM jsonb_to_recordset(%s::jsonb) AS rows(row_number integer, payload jsonb)
    RETURNING 1
)
UPDATE w5_pilot.attempt
SET prediction_sha256 = %s,
    prediction_count = (SELECT count(*) FROM inserted),
    committed_at = clock_timestamp()
WHERE attempt_id = %s
  AND committed_at IS NULL
  AND (SELECT count(*) FROM inserted) > 0
RETURNING attempt_id, prediction_count, committed_at
""".strip()

ISSUE_SCORER_CAPABILITY_SQL = """
SELECT attempt_id, suite, edition, committed_at
FROM w5_pilot.attempt
WHERE attempt_id = %s
  AND committed_at IS NOT NULL
""".strip()

__all__ = [
    "AttemptKey",
    "CLAIM_ATTEMPT_SQL",
    "COMMIT_PREDICTIONS_SQL",
    "CustodyError",
    "ISSUE_SCORER_CAPABILITY_SQL",
    "InMemoryCustody",
    "PredictionCommit",
    "ScorerCapability",
]

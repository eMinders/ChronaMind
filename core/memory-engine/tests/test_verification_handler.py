"""Focused tests for the C-021 verification contract and admission seam."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from custom_memory_engine.api.entry import EntryError
from custom_memory_engine.api.lifecycle_handlers import _verification_record
from custom_memory_engine.engine.verification import SplitWindow, VerificationError, record_verification
from custom_memory_engine.soundness.admission import Ledger, assess


def verification_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "held_out_split_id": "split-synthetic-1",
        "negative_control_slice_id": "control-synthetic-1",
        "support_window": ["2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00"],
        "held_out_window": ["2026-03-01T00:00:00+00:00", "2026-04-01T00:00:00+00:00"],
        "support_context_key": "weekday",
        "held_out_context_key": "weekend",
        "support_artifact_ids": ["support-1"],
        "held_out_artifact_ids": ["held-out-1"],
        "outcome": "verified",
    }
    payload.update(overrides)
    return payload


def test_verification_record_accepts_synthetic_candidate_statistics() -> None:
    record = _verification_record(verification_payload(effective_opportunity=25))

    assert record.support_artifact_ids == ("support-1",)
    assert record.held_out_artifact_ids == ("held-out-1",)
    assert record.effective_opportunity == 25
    assert record.support_window.start == datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    "field", ["held_out_split_id", "negative_control_slice_id", "support_context_key", "held_out_context_key"]
)
def test_verification_identity_requires_text(field: str) -> None:
    with pytest.raises(EntryError) as error:
        _verification_record(verification_payload(**{field: ["invented"]}))
    assert (error.value.code, error.value.detail) == ("validation_error", f"{field}_required")


def test_unrepresentable_utc_window_is_a_validation_error() -> None:
    with pytest.raises(EntryError) as error:
        _verification_record(verification_payload(support_window=["0001-01-01T00:00:00+01:00", "0002-01-01T00:00Z"]))
    assert (error.value.code, error.value.detail) == ("validation_error", "support_window_invalid")


def test_repeated_hour_is_ordered_by_instant() -> None:
    zone = ZoneInfo("America/New_York")
    before = datetime(2025, 11, 2, 1, 55, tzinfo=zone)
    after = datetime(2025, 11, 2, 1, 5, tzinfo=zone, fold=1)
    window = SplitWindow(before, after)
    assert window.start < window.end
    with pytest.raises(VerificationError, match="split_window_is_empty"):
        SplitWindow(after, before)


async def test_verification_batches_all_evidence_pins_with_their_roles() -> None:
    record = _verification_record(verification_payload(outcome="refuted", negative_control_artifact_ids=["control-a"]))
    cursor = AsyncMock()
    cursor.fetchone.side_effect = [
        ("abstraction", "inferred", None, "/u/a/", None),
        (False,),
        (record.held_out_window.end,),
    ]
    cursor.fetchall.return_value = [
        (i, "/u/a/", "private", "observed") for i in ("support-1", "held-out-1", "control-a")
    ]
    cursor.rowcount = 1
    connection = MagicMock()
    connection.cursor.return_value.__aenter__.return_value = cursor
    verification_id = await record_verification(connection, user_id="a", artifact_id="candidate-a", record=record)
    cursor.executemany.assert_awaited_once()
    statement, rows = cursor.executemany.await_args.args
    assert '"verification_artifact"' in statement.as_string()
    assert list(rows) == [
        (verification_id, "a", role, identifier)
        for role, identifier in (
            ("support", "support-1"),
            ("held_out", "held-out-1"),
            ("negative_control", "control-a"),
        )
    ]


def test_verification_record_rejects_invalid_effective_opportunity() -> None:
    with pytest.raises(EntryError) as error:
        _verification_record(verification_payload(effective_opportunity=0))

    assert (error.value.code, error.value.detail) == ("validation_error", "effective_opportunity_invalid")


def test_engine_admission_uses_the_conservative_effective_opportunity() -> None:
    raw = assess(Ledger(40, 0, 0), refutation_attempts=3, negative_control_clean=True)
    conservative = assess(Ledger(25, 0, 0), refutation_attempts=3, negative_control_clean=True)

    assert raw.admissible is True
    assert conservative.admissible is False
    assert "confidence_lower_below_threshold" in conservative.reasons


def test_verification_record_rejects_non_integer_effective_opportunity() -> None:
    with pytest.raises(VerificationError, match="effective_opportunity_invalid"):
        from custom_memory_engine.engine.verification import SplitWindow, VerificationRecord

        VerificationRecord(
            held_out_split_id="split",
            negative_control_slice_id="control",
            support_window=SplitWindow(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC)),
            held_out_window=SplitWindow(datetime(2026, 3, 1, tzinfo=UTC), datetime(2026, 4, 1, tzinfo=UTC)),
            support_context_key="a",
            held_out_context_key="b",
            outcome="verified",
            effective_opportunity=True,
        )

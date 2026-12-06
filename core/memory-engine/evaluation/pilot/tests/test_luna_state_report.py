"""Regression controls for stale choices, historical coincidences, and incomplete snapshots."""

import gzip
import json
from pathlib import Path

import pytest

from evaluation.pilot.luna_state_report import score


@pytest.fixture
def observed():
    archive = Path(__file__).resolve().parents[3] / "reports/w5/luna_pg_snapshots.json.gz"
    return json.loads(gzip.decompress(archive.read_bytes()))


def test_old_caption_return_counts_as_available_but_not_as_evidence_of_recognition(observed):
    result = score(observed)["extract-v4"]
    assert result["states"] == {"correct": 9, "stale": 3, "conflicting": 4}
    assert all(delay is None for delay in result["recognition_delays"].values())
    final = next(
        r for r in observed["snapshots"] if (r["arm"], r["stream"], r["turn"]) == ("extract-v4", "captions", 4)
    )
    active = next(c for c in final["claims"] if c["status"] == "active" and c["subject_key"] == "self")
    active.update(content=final["text"], evidence=[{"turn_id": "t4", "quote": final["text"]}])
    assert score(observed)["extract-v4"]["recognition_delays"]["captions-4"] == 0


def test_duplicate_or_absent_checkpoint_invalidates_complete_result(observed):
    row = observed["snapshots"].pop()
    with pytest.raises(ValueError, match="incomplete_snapshots"):
        score(observed)
    observed["snapshots"].extend((row, row))
    with pytest.raises(ValueError, match="unexpected_snapshot"):
        score(observed)

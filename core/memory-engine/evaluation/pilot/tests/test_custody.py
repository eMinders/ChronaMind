"""Synthetic tests for the W5 custody boundary."""

from pathlib import Path

import pytest

from evaluation.pilot.custody import AttemptKey, CustodyError, InMemoryCustody

SQL_PATH = Path(__file__).parents[1] / "w5_custody.sql"


def test_scorer_cannot_read_before_durable_prediction_commit() -> None:
    custody = InMemoryCustody()
    key = AttemptKey(suite="P", edition="invented-edition")
    custody.claim(key, attempt_id="attempt-a", operator="invented-operator", host="host-a")

    with pytest.raises(CustodyError, match="prediction_commit_required_before_scorer_access"):
        custody.issue_scorer_capability(key)

    commit = custody.commit_predictions(key, payload=b'[{"action": 1}]', row_count=1)
    capability = custody.issue_scorer_capability(key)
    assert capability.attempt_id == "attempt-a"
    assert custody.read_predictions(capability) == b'[{"action": 1}]'
    assert commit.row_count == 1


def test_one_edition_claim_is_exclusive_across_hosts() -> None:
    custody = InMemoryCustody()
    key = AttemptKey(suite="U", edition="invented-edition")
    custody.claim(key, attempt_id="attempt-a", operator="operator-a", host="host-a")

    with pytest.raises(CustodyError, match="edition_already_claimed"):
        custody.claim(key, attempt_id="attempt-b", operator="operator-b", host="host-b")


def test_prediction_commit_is_single_use_and_requires_rows() -> None:
    custody = InMemoryCustody()
    key = AttemptKey(suite="P", edition="invented-edition")
    custody.claim(key, attempt_id="attempt-a", operator="operator-a", host="host-a")

    with pytest.raises(CustodyError, match="prediction_commit_requires_rows"):
        custody.commit_predictions(key, payload=b"", row_count=0)

    custody.commit_predictions(key, payload=b"synthetic", row_count=1)
    with pytest.raises(CustodyError, match="predictions_already_committed"):
        custody.commit_predictions(key, payload=b"replacement", row_count=1)


def test_custody_sql_isolated_from_production_migrations() -> None:
    sql = SQL_PATH.read_text(encoding="utf-8")
    assert "CREATE SCHEMA IF NOT EXISTS w5_pilot" in sql
    assert "UNIQUE (suite, edition)" in sql
    assert "WHERE a.committed_at IS NOT NULL" in sql
    assert "custom_memory_engine/schema" not in str(SQL_PATH)

"""Focused SD-007 tests for the statistics evidence checker."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("check_statistics", ROOT / "scripts" / "check_statistics.py")
assert SPEC and SPEC.loader
checker = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = checker
SPEC.loader.exec_module(checker)


def test_documented_numeric_tables_parse_and_pass() -> None:
    document = (ROOT / "PLAN" / "V2" / "STATISTICS.md").read_text(encoding="utf-8")

    assert checker.audit_documented_tables(document) == []


def test_sparse_r3_regression_rejects_unknown_outcomes() -> None:
    row = checker.ledger(5, 0, 45)

    assert row["conf_lower"] == pytest.approx(0.0333, abs=5e-4)
    assert checker.admitted(row, 0) is False


def test_document_table_mismatch_has_named_failure() -> None:
    document = (ROOT / "PLAN" / "V2" / "STATISTICS.md").read_text(encoding="utf-8")
    mutated = document.replace("| 29 | 0.1194 |", "| 29 | 0.0981 |", 1)

    failures = checker.audit_documented_tables(mutated)

    assert failures == ["§4.2 zero-counter table o=29: printed 0.0981 != computed 0.1194"]

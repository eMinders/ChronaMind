"""Check the committed W4 development record against its per-scenario evidence."""

import json
from collections import Counter
from pathlib import Path

from evaluation.stats.clopper_pearson import cp_upper
from evaluation.suites.null_suite import NullSuiteReport


def test_report_totals_reconcile_with_the_public_calls_and_threshold_audit() -> None:
    path = Path(__file__).resolve().parents[1] / "reports/w4/g4_dev.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    report = NullSuiteReport.model_validate_json(json.dumps(payload["null_suite"]))
    rows = report.scenarios
    assert report.split == "dev" and not report.dirty_tree and not report.passed
    assert report.scenario_total == len({row.scenario_id for row in rows}) == len(rows) == 100
    assert all(row.episode_count == 36 and row.infer_called and row.verify_called for row in rows)
    assert report.false_admissions == sum(row.infer_admitted or row.verify_admitted for row in rows)
    assert report.infer_admissions == sum(row.infer_admitted for row in rows)
    assert report.verify_admissions == sum(row.verify_admitted for row in rows) == 0
    assert report.negative_controls == sum(row.tenant_isolation_clean for row in rows)
    assert report.scenario_cp_upper == cp_upper(report.false_admissions, len(rows))
    assert report.far_tau == report.false_admissions / report.infer_admissions
    assert report.cp_upper == cp_upper(report.false_admissions, report.infer_admissions)
    outcomes = Counter(payload["operation_outcomes"])
    assert outcomes["infer/Receipt"] == outcomes["verify/precondition_failed/admission_bound_unmet"] == len(rows)
    assert outcomes["get/forbidden/None"] == report.negative_controls
    assessments = payload["soundness_assessments"]
    assert sum(item["count"] for item in assessments) == len(rows)
    assert all(float(item["confidence_lower"]) < float(item["tau"]) == report.tau_confidence for item in assessments)

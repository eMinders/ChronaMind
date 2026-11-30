"""Evaluation suites for W4.

Admission calibration remains a pure statistical self-check.  The C-012 null suite is the separate real-engine suite.
"""

from evaluation.suites.admission_calibration import (
    MAX_NULL_FAR,
    AdmissionCalibrationReport,
    StratumResult,
    run_admission_calibration,
)
from evaluation.suites.null_suite import (
    DEFAULT_SEED,
    NullScenario,
    NullScenarioResult,
    NullSuiteReport,
    generate_null_scenarios,
    run_real_null_suite,
    write_dev_report,
)

__all__ = [
    "MAX_NULL_FAR",
    "AdmissionCalibrationReport",
    "StratumResult",
    "run_admission_calibration",
    "DEFAULT_SEED",
    "NullScenario",
    "NullScenarioResult",
    "NullSuiteReport",
    "generate_null_scenarios",
    "run_real_null_suite",
    "write_dev_report",
]

"""Validate the numerical claims in ``PLAN/V2/STATISTICS.md`` (SD-007).

The checker derives the documented tables from the verified evaluation helpers and the
frozen v1 Clopper-Pearson asset.  It reports each failed assertion by table and row.

Run with ``uv run python scripts/check_statistics.py``.  Exit status is zero only when
all document tables and the CP validation asset agree.
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from math import ceil, log
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evaluation.stats.abstraction_metrics import (  # noqa: E402
    confidence_lower as eval_confidence_lower,
)
from evaluation.stats.abstraction_metrics import (
    partial_identification_cp_bounds,
)
from evaluation.stats.admission import assess_admission  # noqa: E402
from evaluation.stats.admission import ledger as eval_ledger  # noqa: E402
from validation.cp_bounds import cp_upper  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STATISTICS_DOCUMENT = ROOT / "PLAN" / "V2" / "STATISTICS.md"
CP_SCRIPT = ROOT / "validation" / "cp_bounds.py"
CP_OUTPUT = ROOT / "validation" / "cp_bounds.output.txt"
TAU_CONF = 0.90
TAU_COV = 0.60


@dataclass(frozen=True)
class TableRow:
    name: str
    values: tuple[float, ...]
    line: int


def _markdown_rows(document: str, start: str, end: str) -> list[TableRow]:
    """Parse numeric cells from one named markdown section."""
    section = document.split(start, 1)[-1]
    if end:
        section = section.split(end, 1)[0]
    rows: list[TableRow] = []
    number = re.compile(r"(?<![A-Za-z])(?:\d+(?:\.\d+)?|\.\d+)(?![A-Za-z])")
    for line_number, line in enumerate(section.splitlines(), 1):
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 2 or set(line.replace("|", "").replace("-", "").replace(":", "").strip()) <= set():
            continue
        values = tuple(float(match.group()) for cell in cells for match in number.finditer(cell))
        if values:
            rows.append(TableRow(cells[0].strip("*` "), values, line_number))
    return rows


def ledger(support: int, counter: int, undetermined: int) -> dict[str, float]:
    """Return the partial-identification ledger used by STATISTICS.md."""
    opportunity = support + counter + undetermined
    if opportunity <= 0:
        raise ValueError("opportunity_count_must_be_positive")
    upper = cp_upper(counter + undetermined, opportunity)
    return {
        "o": opportunity,
        "coverage": (support + counter) / opportunity,
        "conf_lower": 1.0 - upper,
        "cp_upper": upper,
        "rate_lower": counter / opportunity,
        "rate_upper": (counter + undetermined) / opportunity,
    }


def admitted(row: dict[str, float], counter: int) -> bool:
    """Apply the documented local admission conditions."""
    return (
        row["conf_lower"] >= TAU_CONF
        and row["coverage"] >= TAU_COV
        and (counter > 0 or cp_upper(0, int(row["o"])) <= 1.0 - TAU_CONF)
    )


CASES = {
    "sparse_mostly_unknown": (5, 0, 45),
    "all_resolved": (40, 0, 0),
    "some_unknown": (30, 0, 10),
    "small_n": (8, 0, 0),
    "with_counters": (30, 2, 8),
}
EXPECTED = {
    "sparse_mostly_unknown": (50, 0.10, 0.0333, False),
    "all_resolved": (40, 1.00, 0.9119, True),
    "some_unknown": (40, 0.75, 0.5880, False),
    "small_n": (8, 1.00, 0.6306, False),
    "with_counters": (40, 0.80, 0.5880, False),
}


def audit_documented_tables(document: str) -> list[str]:
    """Validate every numeric table that records a derived inference statistic."""
    failures: list[str] = []
    rows = _markdown_rows(document, "### 4.2", "### 4.3")
    expected_orders = (8, 29, 36, 40, 100)
    parsed = {int(row.values[0]): row for row in rows if row.values and row.values[0].is_integer()}
    for opportunity in expected_orders:
        row = parsed.get(opportunity)
        if row is None:
            failures.append(f"§4.2 zero-counter table o={opportunity}: row missing")
            continue
        printed = row.values[1]
        computed = cp_upper(0, opportunity)
        if abs(computed - printed) > 0.00005:
            failures.append(
                f"§4.2 zero-counter table o={opportunity}: printed {printed:.4f} != computed {computed:.4f}"
            )
        section_lines = document.split("### 4.2", 1)[-1].split("### 4.3", 1)[0].splitlines()
        printed_verdict = "yes" in section_lines[row.line - 1].lower()
        computed_verdict = 1.0 - computed >= TAU_CONF
        if printed_verdict != computed_verdict:
            failures.append(f"§4.2 zero-counter table o={opportunity}: admissibility verdict mismatch")

    section = document.split("| Case | r1/r2", 1)[-1].split("| Field | Type", 1)[0]
    expected_corrected = {(5, 45): 0.033, (40, 0): 0.912, (30, 10): 0.588}
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 3 or not cells[0].startswith("`"):
            continue
        counts = re.search(r"s=(\d+),\s*k=(\d+),\s*u=(\d+)", cells[0])
        corrected = re.search(r"\*{0,2}(\d+\.\d+)\*{0,2}(?:\s*→|\s*$)", cells[2])
        if counts is None:
            continue
        if corrected is None:
            failures.append(f"§2.2 corrected confidence table {cells[0]}: row could not be parsed")
            continue
        key = (int(counts.group(1)), int(counts.group(3)))
        expected = expected_corrected.get(key)
        if expected is None or abs(float(corrected.group(1)) - expected) > 0.0005:
            failures.append(f"§2.2 corrected confidence table {cells[0]}: corrected value mismatch")

    acceptance_rows = _markdown_rows(document, "| Assertion | Expected", "The last two assertions")
    required_fragments = ("sparse_mostly_unknown", "all_resolved", "some_unknown", "small_n")
    for fragment in required_fragments:
        if not any(fragment in row.name for row in acceptance_rows):
            failures.append(f"§10 acceptance table: assertion {fragment} missing")
    return failures


def compare_cp_asset() -> list[str]:
    """Compare each numeric CP output row with the regenerated v1 asset to 1e-9."""
    try:
        generated = subprocess.run(
            [sys.executable, str(CP_SCRIPT)], capture_output=True, text=True, check=True, cwd=ROOT
        ).stdout
    except (OSError, subprocess.CalledProcessError) as error:
        return [f"cp_bounds asset: generator failed: {error}"]
    expected = CP_OUTPUT.read_text(encoding="utf-8")
    generated_numbers = [float(value) for value in re.findall(r"(?<![A-Za-z])\d+\.\d+", generated)]
    expected_numbers = [float(value) for value in re.findall(r"(?<![A-Za-z])\d+\.\d+", expected)]
    failures: list[str] = []
    if len(generated_numbers) != len(expected_numbers):
        failures.append(f"cp_bounds asset: numeric row count {len(generated_numbers)} != {len(expected_numbers)}")
        return failures
    for index, (actual, target) in enumerate(zip(generated_numbers, expected_numbers, strict=True), 1):
        if abs(actual - target) > 1e-9:
            failures.append(f"cp_bounds asset numeric value {index}: generated {actual:.12f} != {target:.12f}")
    if generated != expected:
        failures.append("cp_bounds asset: generated text differs from validation/cp_bounds.output.txt")
    return failures


def main() -> int:
    failures = compare_cp_asset()
    document = STATISTICS_DOCUMENT.read_text(encoding="utf-8")
    failures.extend(audit_documented_tables(document))

    print("== named statistics checks ==")
    for name, (support, counter, undetermined) in CASES.items():
        row = ledger(support, counter, undetermined)
        verdict = admitted(row, counter)
        exp_o, exp_cov, exp_conf, exp_adm = EXPECTED[name]
        print(
            f"  {name}: o={int(row['o'])} coverage={row['coverage']:.2f} "
            f"conf_lower={row['conf_lower']:.4f} admitted={verdict}"
        )
        if int(row["o"]) != exp_o:
            failures.append(f"{name}: opportunity {int(row['o'])} != {exp_o}")
        if abs(row["coverage"] - exp_cov) > 5e-3:
            failures.append(f"{name}: coverage {row['coverage']:.4f} != {exp_cov}")
        if abs(row["conf_lower"] - exp_conf) > 5e-4:
            failures.append(f"{name}: confidence_lower {row['conf_lower']:.4f} != {exp_conf}")
        if verdict != exp_adm:
            failures.append(f"{name}: admitted {verdict} != {exp_adm}")

    for label, alpha, expected_n in (("one-sided 95%", 0.05, 29), ("one-sided 97.5%", 0.025, 36)):
        threshold = ceil(log(alpha) / log(TAU_CONF))
        if threshold != expected_n:
            failures.append(f"zero-counter threshold {label}: {threshold} != {expected_n}")

    for support, counter, undetermined in (*CASES.values(), (36, 0, 0), (29, 0, 0), (0, 0, 1), (60, 1, 0)):
        opportunity = support + counter + undetermined
        expected_upper = cp_upper(counter + undetermined, opportunity)
        expected_confidence = 1.0 - expected_upper
        actual_confidence = eval_confidence_lower(support, counter, undetermined)
        _lower, actual_upper = partial_identification_cp_bounds(support, counter, undetermined)
        summary = eval_ledger(support, counter, undetermined)
        assessment = assess_admission(
            support,
            counter,
            undetermined,
            refutation_attempts=3,
            negative_control_clean=True,
        )
        for label, actual, target in (
            ("abstraction_metrics.confidence_lower", actual_confidence, expected_confidence),
            ("abstraction_metrics.cp_upper", actual_upper, expected_upper),
            ("admission.ledger.failure_upper", summary.failure_upper, expected_upper),
            ("admission.ledger.confidence_lower", summary.confidence_lower, expected_confidence),
            ("admission.assess_admission.confidence_lower", assessment.ledger.confidence_lower, expected_confidence),
        ):
            if abs(actual - target) > 1e-9:
                failures.append(f"evaluation agreement ({support},{counter},{undetermined}) {label} differs by >1e-9")

    if failures:
        print("\nFAILED:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("\nALL STATISTICS ASSERTIONS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

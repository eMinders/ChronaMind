"""Deterministic SD-009 dev calibration data and report generation."""

from datetime import date, timedelta
from pathlib import Path

from pydantic import Field

from evaluation.stats.models import StatsRecord
from evaluation.stats.pooling import DailyFacetCounts
from evaluation.stats.sparse_calibration import SparseCalibration, SparseObservation, calibrate_sparse_user

DEFAULT_SEED = 9207
REPORT_PATH = Path(__file__).resolve().parents[2] / "reports" / "calibration" / "sd009_sparse_user.md"


class SparseCalibrationReport(StatsRecord):
    seed: int = Field(ge=0)
    window_days: int = Field(ge=1)
    dissent_cycles: int = Field(ge=1)
    calibrations: tuple[SparseCalibration, ...] = Field(min_length=1)
    verified_retains_thresholds: bool
    provisional_precision_reported: bool
    stated_fast_path_is_self_evidence: bool


def dev_history() -> tuple[DailyFacetCounts, ...]:
    """Return fixed prior-user counts without latent-user or content fields."""
    rows: list[DailyFacetCounts] = []
    for user_index in range(12):
        for day_index in range(2):
            rows.append(
                DailyFacetCounts(
                    profile="dev",
                    facet="preference",
                    user=f"peer_{user_index:02d}",
                    day=date(2026, 1, 1) + timedelta(days=day_index),
                    successes=9,
                    opportunities=10,
                )
            )
    return tuple(rows)


def dev_observations(count: int, *, stated: bool = False) -> tuple[SparseObservation, ...]:
    if count < 3 or count > 10:
        raise ValueError("dev_sparse_calibration_requires_three_to_ten_observations")
    return tuple(
        SparseObservation(
            profile="dev",
            facet="preference",
            user="sparse_user",
            day=date(2026, 1, 10) + timedelta(days=index),
            support=1 if stated else (9 if index < 3 else 10),
            counter=0 if stated else (1 if index < 3 else 0),
            undetermined=0,
            stated_single_valued=stated,
            assert_written=stated,
        )
        for index in range(count)
    )


def run_sparse_calibration(*, seed: int = DEFAULT_SEED) -> SparseCalibrationReport:
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ValueError("nonnegative_integer_seed_required")
    history = dev_history()
    calibrations = tuple(calibrate_sparse_user(dev_observations(count), history) for count in (3, 5, 7, 10)) + (
        calibrate_sparse_user(dev_observations(3, stated=True), history),
    )
    verified = [item for item in calibrations if item.tier == "verified" and item.evidence_kind == "latent_process"]
    return SparseCalibrationReport(
        seed=seed,
        window_days=90,
        dissent_cycles=7,
        calibrations=calibrations,
        verified_retains_thresholds=all(
            item.tau_confidence == 0.90
            and item.tau_coverage == 0.60
            and item.cp_bound_required
            and item.cp_bound_passed
            for item in verified
        ),
        provisional_precision_reported=all(
            item.provisional_precision is not None for item in calibrations if item.tier == "provisional"
        ),
        stated_fast_path_is_self_evidence=all(
            item.evidence_kind == "stated_preference" and not item.cp_bound_required and item.tier == "verified"
            for item in calibrations[-1:]
        ),
    )


def render_report(report: SparseCalibrationReport) -> str:
    lines = [
        "# SD-009 sparse-user calibration",
        "",
        "This dev-only report uses deterministic synthetic counts. It does not read the confirmatory split.",
        "",
        f"- Seed: `{report.seed}`",
        f"- Hierarchical window: `{report.window_days}` days",
        f"- Dissent window: `K = {report.dissent_cycles}` cycles",
        "- Frozen thresholds: `tau_confidence = 0.90`, `tau_coverage = 0.60`",
        "",
        "| observations | evidence | tier | posterior mean / provisional precision | "
        "confidence lower | coverage | CP required |",
        "|---:|---|---|---:|---:|---:|---|",
    ]
    for item in report.calibrations:
        lines.append(
            f"| {item.observations} | {item.evidence_kind} | {item.tier} | "
            f"{item.posterior_mean:.6f} / {item.provisional_precision:.6f} | "
            f"{item.confidence_lower:.6f} | {item.coverage:.6f} | "
            f"{'yes' if item.cp_bound_required else 'no'} |"
        )
    lines.extend(
        [
            "",
            "The 3, 5, and 7 observation behavioural cases remain provisional because their CP-bound admission "
            "gate does not pass. The 10 observation case is verified only when the ordinary CP bound, coverage, "
            "refutation, and negative-control gates pass.",
            "",
            "The stated-preference case is an assert-written single-valued claim. It is verified as self-evidence "
            "and is labelled separately from latent-process calibration. Its result does not convert behavioural "
            "observations into statistical evidence.",
            "",
            "- Verified behavioural case retains thresholds and CP requirements: "
            f"**{report.verified_retains_thresholds}**",
            f"- Provisional precision is reported: **{report.provisional_precision_reported}**",
            f"- Stated fast path is self-evidence: **{report.stated_fast_path_is_self_evidence}**",
        ]
    )
    return "\n".join(lines) + "\n"


def write_report(path: Path = REPORT_PATH) -> SparseCalibrationReport:
    report = run_sparse_calibration()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_report(report), encoding="utf-8")
    return report


if __name__ == "__main__":
    write_report()

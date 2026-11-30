"""Block-level prediction sets and prequential ACI for continuous outcomes."""

from collections.abc import Sequence
from fractions import Fraction
from math import ceil
from typing import Literal, Self

from pydantic import Field, model_validator

from evaluation.stats.models import StatsRecord


class ResidualBlock(StatsRecord):
    """Inclusive observation indices and absolute prediction errors for a completed contiguous block."""

    first: int = Field(ge=0)
    errors: tuple[float, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def absolute_errors(self) -> Self:
        if min(self.errors) < 0:
            raise ValueError("nonnegative_absolute_errors_required")
        return self


class PredictionBand(StatsRecord):
    """A symmetric radius around each forecast in the next block, or the full/empty set."""

    kind: Literal["full", "empty", "radius"]
    radius: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def consistent_radius(self) -> Self:
        if (self.kind == "radius") != (self.radius is not None):
            raise ValueError("radius_required_only_for_bounded_band")
        return self


class AdaptiveLook(StatsRecord):
    first: int
    alpha_before: float
    band: PredictionBand
    missed: bool
    alpha_after: float


def _scores_before(blocks: Sequence[ResidualBlock], first: int) -> list[float]:
    if type(first) is not int or first < 0 or not blocks:
        raise ValueError("prior_calibration_blocks_required")
    end = 0
    scores = []
    for block in blocks:
        if block.first < end:
            raise ValueError("overlapping_or_unordered_blocks")
        end = block.first + len(block.errors)
        scores.append(max(block.errors))
    if first < end:
        raise ValueError("prediction_overlaps_calibration")
    return scores


def _band(scores: list[float], level: float) -> PredictionBand:
    rank = ceil((len(scores) + 1) * (1 - Fraction(str(level))))
    if rank > len(scores):
        return PredictionBand(kind="full")
    if rank < 1:
        return PredictionBand(kind="empty")
    return PredictionBand(kind="radius", radius=sorted(scores)[rank - 1])


def block_conformal(calibration: Sequence[ResidualBlock], *, first: int, alpha: float = 0.1) -> PredictionBand:
    """Use the finite-calibration rank of block maxima for simultaneous within-block prediction."""
    if type(alpha) not in (int, float) or not 0 < alpha < 1:
        raise ValueError("invalid_target_miscoverage")
    return _band(_scores_before(calibration, first), alpha)


def adaptive_conformal(
    calibration: Sequence[ResidualBlock], future: Sequence[ResidualBlock], *, alpha: float = 0.1, gamma: float = 0.05
) -> tuple[AdaptiveLook, ...]:
    """Replay in temporal order with a rolling calibration window of the initial block count."""
    if type(alpha) not in (int, float) or not 0 < alpha < 1 or type(gamma) not in (int, float) or not 0 < gamma <= 1:
        raise ValueError("invalid_aci_parameters")
    if not future:
        raise ValueError("prediction_blocks_required")
    scores = _scores_before(calibration, future[0].first)
    level = alpha
    looks = []
    end = future[0].first
    for block in future:
        if block.first < end:
            raise ValueError("overlapping_or_unordered_blocks")
        band = _band(scores, level)
        observed = max(block.errors)
        missed = band.kind == "empty" or (band.radius is not None and observed > band.radius)
        updated = level + gamma * (alpha - missed)
        looks.append(
            AdaptiveLook(first=block.first, alpha_before=level, band=band, missed=missed, alpha_after=updated)
        )
        level = updated
        end = block.first + len(block.errors)
        scores = [*scores[1:], observed]
    return tuple(looks)

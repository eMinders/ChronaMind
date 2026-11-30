"""Verification-slice majority reference and one-sided whole-block label permutation test."""

from collections.abc import Sequence
from itertools import permutations
from math import factorial
from typing import Literal, Self

import numpy as np
from pydantic import Field, model_validator

from evaluation.stats.models import StatsRecord


class VerificationBlock(StatsRecord):
    predictions: tuple[bool, ...] = Field(min_length=1)
    labels: tuple[bool, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def aligned(self) -> Self:
        if len(self.labels) != len(self.predictions):
            raise ValueError("paired_labels_required")
        return self


class VerificationReference(StatsRecord):
    majority_label: bool
    prevalence: float
    base_rate_accuracy: float
    accuracy: float
    p_value: float
    extreme_count: int
    permutations: int
    seed: int
    method: Literal["enumerated", "monte_carlo"]


def verification_reference(
    blocks: Sequence[VerificationBlock], *, seed: int = 0, draws: int = 10_000
) -> VerificationReference:
    """Hold forecasts fixed while permuting entire equal-length label vectors, counting ties as extreme."""
    if len(blocks) < 2 or len({len(b.labels) for b in blocks}) != 1:
        raise ValueError("two_or_more_equal_length_blocks_required")
    if type(seed) is not int or seed < 0 or type(draws) is not int or draws < 1:
        raise ValueError("invalid_permutation_parameters")
    labels = np.array([b.labels for b in blocks])
    predictions = np.array([b.predictions for b in blocks])
    matches = int(np.count_nonzero(labels == predictions))
    positives = int(labels.sum())
    count = len(blocks)
    rng = np.random.default_rng(seed)
    enumerate_all = count <= 8
    if enumerate_all:
        orders = permutations(range(count))
        n = factorial(count)
    else:
        orders = (rng.permutation(count) for _ in range(draws))
        n = draws
    extreme = sum(int(np.count_nonzero(labels[list(order)] == predictions) >= matches) for order in orders)
    return VerificationReference(
        majority_label=2 * positives > labels.size,
        prevalence=positives / labels.size,
        base_rate_accuracy=max(positives, labels.size - positives) / labels.size,
        accuracy=matches / labels.size,
        p_value=extreme / n if enumerate_all else (extreme + 1) / (n + 1),
        extreme_count=extreme,
        permutations=n,
        method="enumerated" if enumerate_all else "monte_carlo",
        seed=seed,
    )

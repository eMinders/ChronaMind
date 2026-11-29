from itertools import permutations

import pytest

from evaluation.stats.block_null import VerificationBlock, verification_reference
from evaluation.stats.temporal import ResidualBlock, adaptive_conformal, block_conformal


def block(i: int, *errors: float) -> ResidualBlock:
    return ResidualBlock(first=i, errors=errors)


def test_exchangeable_block_orderings_have_the_hand_computed_simultaneous_coverage() -> None:
    covered = 0
    for order in permutations([1, 2, 3, 4]):
        history = [block(i * 2, 0, v) for i, v in enumerate(order[:-1])]
        band = block_conformal(history, first=6, alpha=0.25)
        assert band.radius is not None and band.radius == max(order[:-1])
        covered += int(order[-1] <= band.radius)
        assert block_conformal(history, first=6, alpha=0.1).kind == "full"
    assert covered == 18


def test_aci_is_prequential_and_long_run_error_tracks_target_under_drift() -> None:
    history = [block(i, i) for i in range(4)]
    future = [block(i, i if (i // 100) % 2 else 0) for i in range(4, 2004)]
    looks = adaptive_conformal(history, future, alpha=0.2, gamma=0.25)
    assert looks[0].band.radius == 3 and not looks[0].missed
    assert looks[0].alpha_after == pytest.approx(0.25)
    swapped = adaptive_conformal(history, [block(4, 1000)], alpha=0.2, gamma=0.25)[0]
    assert swapped.band == looks[0].band and swapped.missed
    assert swapped.alpha_after == pytest.approx(0)
    assert any(look.band.kind == "empty" for look in looks)
    assert any(look.band.kind == "full" for look in looks)
    assert abs(sum(look.missed for look in looks) / len(looks) - 0.2) < 0.003


def test_overlap_negative_and_nonfinite_residuals_are_rejected() -> None:
    for error in [-1, float("nan")]:
        with pytest.raises(ValueError):
            block(0, error)
    with pytest.raises(ValueError, match="overlaps"):
        block_conformal([block(3, 1, 2)], first=4)
    with pytest.raises(ValueError, match="unordered"):
        adaptive_conformal([block(0, 0)], [block(1, 0, 1), block(2, 0)])
    with pytest.raises(ValueError, match="invalid_aci"):
        adaptive_conformal([block(0, 0)], [block(1, 0)], gamma=float("nan"))


def test_permutation_moves_labels_together_and_counts_prevalence_and_ties() -> None:
    a = VerificationBlock(labels=(True, True), predictions=(True, True))
    b = VerificationBlock(labels=(False, False), predictions=(False, False))
    ref = verification_reference([a, a, b])
    assert ref.majority_label and ref.prevalence == ref.base_rate_accuracy == 2 / 3
    assert (ref.accuracy, ref.extreme_count, ref.permutations, ref.p_value) == (1, 2, 6, 1 / 3)
    sampled = verification_reference([a, b] * 5, seed=10, draws=200)
    assert sampled == verification_reference([a, b] * 5, seed=10, draws=200)
    assert sampled.method == "monte_carlo" and not sampled.majority_label
    assert sampled.p_value == (sampled.extreme_count + 1) / 201
    with pytest.raises(ValueError, match="equal_length"):
        verification_reference([a, VerificationBlock(labels=(True,), predictions=(False,))])


def test_null_retains_label_order_within_blocks_of_equal_prevalence() -> None:
    rising = VerificationBlock(labels=(False, True), predictions=(False, True))
    falling = VerificationBlock(labels=(True, False), predictions=(True, False))
    ref = verification_reference([rising, falling])
    assert (ref.prevalence, ref.accuracy, ref.extreme_count, ref.permutations) == (0.5, 1, 1, 2)

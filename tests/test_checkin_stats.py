import math
import random

import pytest

from ayin.analysis.checkin.stats import (
    RANDOM_PERMUTATIONS,
    block_permutation_p,
    min_p_value,
    ranks,
    spearman,
    within_block_rho,
)


def blocks(values, size=7):
    return [values[i : i + size] for i in range(0, len(values), size)]


def test_ranks_give_ties_their_average():
    assert ranks([10, 20, 20, 30]) == [1.0, 2.5, 2.5, 4.0]
    assert ranks([5, 5, 5]) == [2.0, 2.0, 2.0]
    assert ranks([]) == []


def test_spearman_known_values():
    assert spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)
    assert spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1.0)
    assert spearman([1, 2, 3, 4, 5], [2, 1, 4, 3, 5]) == pytest.approx(0.8)
    assert spearman([1, 2, 2, 3], [1, 2, 3, 3]) == pytest.approx(5 / 6)


def test_a_constant_series_has_no_correlation():
    assert spearman([3, 3, 3, 3], [1, 2, 3, 4]) is None
    assert block_permutation_p(blocks([2] * 14), blocks(list(range(14))), seed=1) == (None, None)


@pytest.mark.parametrize(
    ("weeks", "expected"),
    [(3, 1 / 6), (5, 1 / 120), (6, 1 / 720), (7, 1 / 5040), (8, 1 / 10000), (30, 1 / 10000)],
)
def test_the_smallest_possible_p_depends_on_the_number_of_weeks(weeks, expected):
    assert min_p_value(weeks) == pytest.approx(expected)
    assert RANDOM_PERMUTATIONS == 9999


def test_identical_series_reach_the_smallest_p_with_six_weeks():
    x = [float(v) for v in range(42)]
    rho, p = block_permutation_p(blocks(x), blocks(x), seed=1)

    assert rho == pytest.approx(1.0) and p == pytest.approx(1 / 720)


def test_with_three_weeks_p_cannot_go_below_one_sixth():
    x = [float(v) for v in range(21)]
    _, p = block_permutation_p(blocks(x), blocks(x), seed=1)

    assert p == pytest.approx(1 / 6)


def test_sign_does_not_change_the_two_sided_p():
    rng = random.Random(3)
    x = [rng.random() for _ in range(49)]
    y = [rng.random() for _ in range(49)]
    rho, p = block_permutation_p(blocks(x), blocks(y), seed=1)
    rho2, p2 = block_permutation_p(blocks([-v for v in x]), blocks(y), seed=1)

    assert rho2 == pytest.approx(-rho) and p2 == pytest.approx(p)


def test_a_shared_weekday_pattern_is_not_an_association():
    # both series dip on the same weekdays; the noise is independent
    rng = random.Random(5)
    pattern = [1, 2, 3, 4, 5, 8, 9]
    x = [pattern[d % 7] + rng.random() for d in range(70)]
    y = [pattern[d % 7] + rng.random() for d in range(70)]
    rho, p = block_permutation_p(blocks(x), blocks(y), seed=1)

    assert rho > 0.5  # a plain day-by-day test would call this strong
    assert p > 0.2  # shuffling whole weeks keeps the weekdays aligned, so it cannot


def test_a_real_association_between_weeks_is_found():
    rng = random.Random(8)
    x = [rng.random() * 10 for _ in range(70)]
    y = [v + rng.random() for v in x]
    rho, p = block_permutation_p(blocks(x), blocks(y), seed=1)

    assert rho > 0.9 and p < 0.01


def test_the_result_is_deterministic_for_a_seed_and_depends_on_it_only_slightly():
    rng = random.Random(9)
    x = [rng.random() for _ in range(70)]
    y = [rng.random() + 0.3 * v for v in x]
    first = block_permutation_p(blocks(x), blocks(y), seed=7)
    again = block_permutation_p(blocks(x), blocks(y), seed=7)
    other = block_permutation_p(blocks(x), blocks(y), seed=8)

    assert first == again and abs(first[1] - other[1]) < 0.02


def test_false_positives_stay_near_the_nominal_five_percent():
    rng = random.Random(2026)
    hits = 0
    runs = 400
    for run in range(runs):
        x = [rng.random() for _ in range(70)]
        y = [rng.random() for _ in range(70)]
        _, p = block_permutation_p(blocks(x), blocks(y), seed=run, permutations=499)
        hits += p <= 0.05
    assert 0.02 <= hits / runs <= 0.09


def test_false_positives_stay_controlled_with_few_weeks_and_tied_scores():
    rng = random.Random(77)
    hits = 0
    runs = 300
    for run in range(runs):
        x = [rng.random() for _ in range(42)]
        y = [rng.randint(1, 5) for _ in range(42)]  # mood-like: many ties
        _, p = block_permutation_p(blocks(x), blocks(y), seed=run)
        hits += p <= 0.05
    assert hits / runs <= 0.09


def test_within_week_rho_separates_a_slow_trend_from_a_daily_association():
    rng = random.Random(4)
    slow_x, slow_y, daily_x, daily_y = [], [], [], []
    for week in range(10):
        for _ in range(7):
            slow_x.append(week + rng.random())  # moves slowly across weeks
            slow_y.append(week + rng.random())
            a = rng.random()
            daily_x.append(a)
            daily_y.append(a + 0.1 * rng.random())
    slow = within_block_rho(blocks(slow_x), blocks(slow_y))
    daily = within_block_rho(blocks(daily_x), blocks(daily_y))

    assert spearman(slow_x, slow_y) > 0.8 and abs(slow) < 0.35
    assert daily > 0.8


def test_unequal_blocks_are_refused():
    with pytest.raises(ValueError):
        block_permutation_p([[1, 2], [3]], [[1, 2], [3, 4]], seed=1)
    assert math.isclose(min_p_value(1), 1.0)

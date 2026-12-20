"""Spearman correlation with a block permutation test. Standard library only.

The test keeps each calendar week intact and shuffles the order of whole weeks of one series
against the other. That keeps the weekday pattern and short-term runs inside a week, so an
association must hold between weeks, not just because both series dip on Mondays.

With B complete weeks there are B! orderings, so the smallest possible p-value is 1/B!:
3 weeks cannot go below 0.17, 6 weeks reach 0.0014.
"""

from __future__ import annotations

import itertools
import math
import random
from collections.abc import Sequence

EXACT_MAX_BLOCKS = 7  # up to 7! = 5040 orderings are enumerated
RANDOM_PERMUTATIONS = 9999
TOLERANCE = 1e-9


def ranks(values: Sequence[float]) -> list[float]:
    """Average ranks (1-based); equal values share the mean of their positions."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    result = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start
        while end + 1 < len(order) and values[order[end + 1]] == values[order[start]]:
            end += 1
        mean_rank = (start + end) / 2 + 1
        for k in range(start, end + 1):
            result[order[k]] = mean_rank
        start = end + 1
    return result


def _centered(values: Sequence[float]) -> list[float]:
    r = ranks(values)
    mean = sum(r) / len(r)
    return [v - mean for v in r]


def spearman(x: Sequence[float], y: Sequence[float]) -> float | None:
    """Spearman rho, or None when either series is constant."""
    cx, cy = _centered(x), _centered(y)
    sx = math.sqrt(sum(v * v for v in cx))
    sy = math.sqrt(sum(v * v for v in cy))
    if sx == 0 or sy == 0:
        return None
    return sum(a * b for a, b in zip(cx, cy, strict=True)) / (sx * sy)


def min_p_value(blocks: int, permutations: int = RANDOM_PERMUTATIONS) -> float:
    """The smallest p-value the permutation test can give for this many blocks."""
    if blocks <= EXACT_MAX_BLOCKS:
        return 1 / math.factorial(blocks)
    return 1 / (permutations + 1)


def block_permutation_p(
    x_blocks: Sequence[Sequence[float]],
    y_blocks: Sequence[Sequence[float]],
    *,
    seed: int,
    permutations: int = RANDOM_PERMUTATIONS,
) -> tuple[float | None, float | None]:
    """(rho, p) for x against y, where the blocks of x are shuffled as whole units.

    Ranks are taken over all days together; the permuted statistic only changes which block of
    x sits against which block of y. Two-sided: p counts orderings with |rho| at least as large.
    """
    b = len(x_blocks)
    sizes = {len(block) for block in [*x_blocks, *y_blocks]}
    if b == 0 or len(y_blocks) != b or len(sizes) != 1:
        raise ValueError("blocks must be equally long and equally many")
    flat_x = [v for block in x_blocks for v in block]
    flat_y = [v for block in y_blocks for v in block]
    size = len(x_blocks[0])
    cx, cy = _centered(flat_x), _centered(flat_y)
    sx = math.sqrt(sum(v * v for v in cx))
    sy = math.sqrt(sum(v * v for v in cy))
    if sx == 0 or sy == 0:
        return None, None
    # table[i][j]: dot product of x block i sitting against y block j
    table = [
        [sum(cx[i * size + k] * cy[j * size + k] for k in range(size)) for j in range(b)]
        for i in range(b)
    ]
    scale = sx * sy
    observed = sum(table[i][i] for i in range(b)) / scale
    limit = abs(observed) - TOLERANCE
    if b <= EXACT_MAX_BLOCKS:
        total = math.factorial(b)
        hits = sum(
            1
            for order in itertools.permutations(range(b))
            if abs(sum(table[i][j] for j, i in enumerate(order))) / scale >= limit
        )
        return observed, hits / total
    rng = random.Random(seed)
    order = list(range(b))
    hits = 0
    for _ in range(permutations):
        rng.shuffle(order)
        if abs(sum(table[i][j] for j, i in enumerate(order))) / scale >= limit:
            hits += 1
    return observed, (hits + 1) / (permutations + 1)


def within_block_rho(
    x_blocks: Sequence[Sequence[float]], y_blocks: Sequence[Sequence[float]]
) -> float | None:
    """Spearman of the day-to-day deviations from each week's own average.

    Close to rho when the association holds within weeks; much weaker when it comes from
    slow movement between weeks.
    """

    def deviations(blocks):
        out = []
        for block in blocks:
            mean = sum(block) / len(block)
            out += [v - mean for v in block]
        return out

    return spearman(deviations(x_blocks), deviations(y_blocks))

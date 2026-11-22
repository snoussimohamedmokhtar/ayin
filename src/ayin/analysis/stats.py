"""Robust statistics. Money stays in integer minor units."""

from __future__ import annotations

import statistics
from collections.abc import Sequence

MODIFIED_Z_CONSTANT = 0.6745  # makes MAD comparable to a standard deviation


def median_minor(values: Sequence[int]) -> int:
    """Median of integer minor units, rounded to a whole unit (ties away from zero)."""
    if not values:
        raise ValueError("median of empty sequence")
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    total = ordered[mid - 1] + ordered[mid]
    half, remainder = divmod(abs(total), 2)
    return (half + remainder) * (1 if total >= 0 else -1)


def mad(values: Sequence[float]) -> float:
    """Median absolute deviation (unscaled)."""
    center = statistics.median(values)
    return statistics.median(abs(value - center) for value in values)


def modified_z(value: float, center: float, mad_value: float) -> float | None:
    """Iglewicz-Hoaglin modified z-score; None when MAD is 0 (no spread to compare to)."""
    if mad_value == 0:
        return None
    return MODIFIED_Z_CONSTANT * (value - center) / mad_value

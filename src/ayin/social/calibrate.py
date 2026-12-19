"""Checks that the time strings of an export mean what the mapping says they mean.

Nothing here changes any data: the import only reports. Two independent checks:

1. String vs epoch. Where one record holds both a time string and an epoch-seconds number
   (live comments: CommentTime and RawTime), the difference between the string, read in the
   mapping's zone, and the epoch should be zero. If it is not, the zone is probably wrong,
   and the report says which one would make them agree.
2. Hour histograms. Views and logins happen at the same hours of the day, so the 24-hour
   histograms of the two lists should line up. A shift means one list is written in a
   different zone from the other.
"""

from __future__ import annotations

import statistics
from collections import Counter
from dataclasses import dataclass

MIN_EVENTS_FOR_HISTOGRAM = 200
TOLERANCE_MINUTES = 1.0


@dataclass(frozen=True)
class EpochCheck:
    pairs: int
    median: float
    low: float
    high: float


def epoch_check(differences_minutes: list[float]) -> EpochCheck | None:
    if not differences_minutes:
        return None
    return EpochCheck(
        len(differences_minutes),
        statistics.median(differences_minutes),
        min(differences_minutes),
        max(differences_minutes),
    )


def format_offset(minutes: int) -> str:
    sign = "+" if minutes >= 0 else "-"
    return f"{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def epoch_lines(stream: str, check: EpochCheck, assume_minutes: int) -> tuple[str, str | None]:
    """(the report line, a warning if the strings disagree with the epoch)."""
    line = (
        f"time check, stream '{stream}': {check.pairs:,} string/epoch pairs, "
        f"string minus epoch: median {check.median:+.0f} min "
        f"(min {check.low:+.0f}, max {check.high:+.0f})"
    )
    if abs(check.median) < TOLERANCE_MINUTES:
        return line, None
    suggested = assume_minutes + round(check.median)
    hint = (
        f"the strings look like {format_offset(suggested)} time; "
        if suggested % 15 == 0 and abs(suggested) <= 14 * 60
        else ""
    )
    warning = (
        f"stream '{stream}': time strings disagree with their epoch values by "
        f"{check.median:+.0f} min using zone {format_offset(assume_minutes)}; {hint}"
        "check assume_zone in the mapping (nothing was changed)"
    )
    return line, warning


def hour_histogram(hours: list[int]) -> list[int]:
    counts = Counter(hours)
    return [counts[h] for h in range(24)]


def best_shift(reference: list[int], other: list[int]) -> int:
    """Whole hours h in [-12, 12] such that `other` moved by h best matches `reference`.

    Positive h: `other` is written h hours later than `reference`. Ties go to the smaller |h|.
    """
    total_a, total_b = sum(reference), sum(other)
    a = [x / total_a for x in reference]
    b = [x / total_b for x in other]
    best, best_distance = 0, float("inf")
    for h in sorted(range(-12, 13), key=lambda v: (abs(v), v)):
        distance = sum(abs(a[i] - b[(i + h) % 24]) for i in range(24))
        if distance < best_distance - 1e-12:
            best, best_distance = h, distance
    return best


def histogram_lines(
    reference_name: str, reference: list[int], other_name: str, other: list[int]
) -> tuple[str, str | None]:
    if sum(reference) < MIN_EVENTS_FOR_HISTOGRAM or sum(other) < MIN_EVENTS_FOR_HISTOGRAM:
        return (
            f"hour check, {other_name} vs {reference_name}: not enough data "
            f"(needs {MIN_EVENTS_FOR_HISTOGRAM} of each)",
            None,
        )
    shift = best_shift(reference, other)
    line = f"hour check, {other_name} vs {reference_name}: best-matching shift {shift:+d} h"
    if shift == 0:
        return line, None
    return line, (
        f"{other_name} look {shift:+d} h later than {reference_name} in time of day; "
        "they may be written in different zones (nothing was changed)"
    )

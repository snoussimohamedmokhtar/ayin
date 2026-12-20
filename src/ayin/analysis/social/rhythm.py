"""Drift of the daily longest quiet gap in views logged.

For each day the longest stretch with no view logged is found inside a noon-to-noon window (the
gap must start in the window; it may end the next morning). Start and end are minutes after that
day's local midnight, so a gap from 01:30 to 09:10 the next day is 1530 to 2110 (shown as clock
times). No meaning is given to the gap; it is not sleep.
"""

from __future__ import annotations

import bisect
import statistics
from datetime import date, datetime, time, timedelta

from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.periods import Period
from ayin.analysis.social.common import split_weeks, stream_window, week_end, window_text
from ayin.analysis.social.data import SocialEvent
from ayin.analysis.timeline import (
    clock_text,
    insufficient_data,
    minutes_text,
    sample_evidence,
    week_key,
)

NOON = 12 * 60


def longest_quiet_gap(
    locals_sorted: list[datetime], day: date, *, min_views: int
) -> tuple[int, int] | None:
    """(start, end) in minutes after `day`'s midnight, or None for a day with too few views."""
    midnight = datetime.combine(day, time())
    lo = bisect.bisect_left(locals_sorted, midnight + timedelta(minutes=NOON))
    hi = bisect.bisect_left(locals_sorted, midnight + timedelta(minutes=NOON + 24 * 60))
    if hi - lo < min_views or hi >= len(locals_sorted):
        return None  # nothing after the window: the gap's end is unknown
    best: tuple[float, int, int] | None = None
    for i in range(lo, hi):
        a, b = locals_sorted[i], locals_sorted[i + 1]
        seconds = (b - a).total_seconds()
        if best is None or seconds > best[0]:
            best = (seconds, i, i + 1)
    assert best is not None
    _, i, j = best
    start = (locals_sorted[i] - midnight).total_seconds() / 60
    end = (locals_sorted[j] - midnight).total_seconds() / 60
    return round(start), round(end)


def rhythm_drift(
    events: list[SocialEvent],
    *,
    as_of: date,
    stream: str = "views",
    recent_weeks: int = 3,
    baseline_weeks: int = 8,
    min_baseline_weeks: int = 4,
    min_views_per_day: int = 20,
    min_days_per_week: int = 4,
    shift_minutes: int = 60,
    unstable_minutes: int = 360,
    early_start_hour: int = 10,
) -> list[Finding]:
    """Weekly median start and end of the daily longest quiet gap: last weeks against before."""
    window = stream_window(events, stream, as_of)
    if window is None:
        return []
    # Views after the last complete week are needed to close the final gap, so use all of them.
    all_locals = sorted(e.local for e in events if e.stream == stream)
    by_week: dict[date, list[tuple[int, int]]] = {}
    for monday in window.weeks:
        days = []
        for i in range(7):
            gap = longest_quiet_gap(
                all_locals, monday + timedelta(days=i), min_views=min_views_per_day
            )
            if gap is not None:
                days.append(gap)
        by_week[monday] = days
    usable = [w for w in window.weeks if len(by_week[w]) >= min_days_per_week]
    split = split_weeks(
        usable, recent=recent_weeks, baseline=baseline_weeks, min_baseline=min_baseline_weeks
    )
    if split is None:
        return [
            insufficient_data(
                f"social_rhythm_drift_{stream}",
                f"the daily longest quiet gap in {stream}",
                period=Period(window.first_day, window.as_of),
                have={
                    "complete_weeks_with_enough_days": len(usable),
                    "complete_weeks": len(window.weeks),
                },
                need={"complete_weeks_with_enough_days": recent_weeks + min_baseline_weeks},
            )
        ]
    recent, baseline = split

    def weekly(week: date, which: int) -> float:
        return statistics.median(gap[which] for gap in by_week[week])

    def summary_of(weeks: list[date]) -> tuple[int, int]:
        return (
            round(statistics.median(weekly(w, 0) for w in weeks)),
            round(statistics.median(weekly(w, 1) for w in weeks)),
        )

    r_start, r_end = summary_of(recent)
    b_start, b_end = summary_of(baseline)
    d_start, d_end = r_start - b_start, r_end - b_end

    def direction(delta: int) -> str:
        if delta >= shift_minutes:
            return "later"
        if delta <= -shift_minutes:
            return "earlier"
        return "steady"

    def start_counts(weeks: list[date]) -> dict[str, int]:
        starts = [gap[0] % (24 * 60) for w in weeks for gap in by_week[w]]
        early = sum(1 for m in starts if m < early_start_hour * 60)
        return {"start_00_to_10": early, "start_other": len(starts) - early}

    start_dir, end_dir = direction(d_start), direction(d_end)
    unstable = abs(d_start) >= unstable_minutes or abs(d_end) >= unstable_minutes
    if unstable:
        drift = "unstable"
    else:
        drift = "steady" if start_dir == end_dir == "steady" else "shifted"
    counts = {"recent": start_counts(recent), "baseline": start_counts(baseline)}
    recent_set = set(recent)
    sample = [e for e in window.events if e.day - timedelta(days=e.day.weekday()) in recent_set]
    parts = []
    if start_dir != "steady":
        parts.append(f"starts {start_dir} ({minutes_text(abs(d_start))})")
    if end_dir != "steady":
        parts.append(f"ends {end_dir} ({minutes_text(abs(d_end))})")
    change = "; ".join(parts) if parts else "no shift of an hour or more"
    both = (
        f"{clock_text(r_start)}-{clock_text(r_end)} over the last {len(recent)} weeks "
        f"({week_key(recent[0])}..{week_key(recent[-1])}), against "
        f"{clock_text(b_start)}-{clock_text(b_end)} over the {len(baseline)} weeks before"
    )
    if unstable:
        r, b = counts["recent"], counts["baseline"]
        summary = (
            f"In these weeks the longest quiet gap in {stream} logged moved between night and "
            f"daytime (not a rhythm change): typical gap {both}. Days whose longest gap started "
            f"between 00:00 and {early_start_hour:02d}:00 against outside that range: "
            f"{r['start_00_to_10']} against {r['start_other']} in the last weeks, "
            f"{b['start_00_to_10']} against {b['start_other']} before. "
            f"Window {window_text(window.weeks)}."
        )
    else:
        summary = (
            f"Longest quiet gap in {stream} logged: {change}. Typical gap {both}. "
            f"Window {window_text(window.weeks)}."
        )
    return [
        make_finding(
            "social_rhythm_drift",
            {"stream": stream, "as_of_week": week_key(recent[-1])},
            period=Period(recent[0], week_end(recent[-1])),
            currency=None,
            numbers={
                "stream": stream,
                "window": window_text(window.weeks),
                "trend": drift,
                "start_direction": start_dir,
                "end_direction": end_dir,
                "recent_weeks": [week_key(w) for w in recent],
                "baseline_weeks": [week_key(w) for w in baseline],
                "recent_start": clock_text(r_start),
                "recent_end": clock_text(r_end),
                "baseline_start": clock_text(b_start),
                "baseline_end": clock_text(b_end),
                "start_shift_minutes": d_start,
                "end_shift_minutes": d_end,
                "shift_threshold_minutes": shift_minutes,
                "unstable_threshold_minutes": unstable_minutes,
                "days_by_gap_start": counts,
                "weeks_left_out": len(window.weeks) - len(usable),
                "start_by_week": {week_key(w): round(weekly(w, 0)) for w in baseline + recent},
                "end_by_week": {week_key(w): round(weekly(w, 1)) for w in baseline + recent},
            },
            summary=summary,
            evidence=sample_evidence(sample),
            assumptions=(
                "Times are local. The longest quiet gap is the longest stretch with no view "
                "logged, searched from 12:00 to 12:00 the next day; it is not sleep.",
                f"Days with fewer than {min_views_per_day} views logged are skipped, and weeks "
                f"with fewer than {min_days_per_week} such days are left out.",
                "Medians per week, then medians across weeks.",
            ),
        )
    ]

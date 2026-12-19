"""Late-night share of views logged, and views logged between midnight and the early morning.

Counts and local clock times only. A late-night view is one logged between 23:00 and 05:00.
"""

from __future__ import annotations

import statistics
from collections import Counter
from datetime import date, timedelta

from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.periods import Period
from ayin.analysis.social.common import (
    is_night,
    split_weeks,
    stream_window,
    week_end,
    window_text,
)
from ayin.analysis.social.data import SocialEvent
from ayin.analysis.timeline import insufficient_data, sample_evidence, trend_points, week_key


def late_night(
    events: list[SocialEvent],
    *,
    as_of: date,
    stream: str = "views",
    recent_weeks: int = 3,
    baseline_weeks: int = 8,
    min_baseline_weeks: int = 4,
    min_views_per_week: int = 50,
    share_points: float = 5.0,
    early_end_hour: int = 5,
) -> list[Finding]:
    """Weekly share of views in 23:00-05:00: the last weeks against the weeks before."""
    window = stream_window(events, stream, as_of)
    if window is None:
        return []
    total: Counter[date] = Counter()
    night: Counter[date] = Counter()
    early_per_day: Counter[date] = Counter()
    for e in window.events:
        week = e.day - timedelta(days=e.day.weekday())
        total[week] += 1
        if is_night(e.local.hour):
            night[week] += 1
        if e.local.hour < early_end_hour:
            early_per_day[e.day] += 1
    usable = [w for w in window.weeks if total[w] >= min_views_per_week]
    split = split_weeks(
        usable, recent=recent_weeks, baseline=baseline_weeks, min_baseline=min_baseline_weeks
    )
    if split is None:
        return [
            insufficient_data(
                f"social_late_night_{stream}",
                f"the late-night share of {stream}",
                period=Period(window.first_day, window.as_of),
                have={
                    "complete_weeks_with_enough_views": len(usable),
                    "complete_weeks": len(window.weeks),
                },
                need={"complete_weeks_with_enough_views": recent_weeks + min_baseline_weeks},
            )
        ]
    recent, baseline = split

    def share(week: date) -> float:
        return 100 * night[week] / total[week]

    def early_nights(weeks: list[date]) -> list[int]:
        return [early_per_day[w + timedelta(days=i)] for w in weeks for i in range(7)]

    recent_share = statistics.median(share(w) for w in recent)
    baseline_share = statistics.median(share(w) for w in baseline)
    recent_early = statistics.median(early_nights(recent))
    baseline_early = statistics.median(early_nights(baseline))
    trend = trend_points(recent_share, baseline_share, share_points)
    wording = {"up": "is up", "down": "is down", "steady": "is steady"}[trend]
    recent_set = set(recent)
    evidence = sample_evidence(
        [
            e
            for e in window.events
            if e.day - timedelta(days=e.day.weekday()) in recent_set and is_night(e.local.hour)
        ]
    )
    return [
        make_finding(
            "social_late_night",
            {"stream": stream, "as_of_week": week_key(recent[-1])},
            period=Period(recent[0], week_end(recent[-1])),
            currency=None,
            numbers={
                "stream": stream,
                "window": window_text(window.weeks),
                "night_window": "23:00-05:00",
                "trend": trend,
                "recent_weeks": [week_key(w) for w in recent],
                "baseline_weeks": [week_key(w) for w in baseline],
                "recent_median_share_percent": round(recent_share, 1),
                "baseline_median_share_percent": round(baseline_share, 1),
                "recent_median_early_views_per_night": float(recent_early),
                "baseline_median_early_views_per_night": float(baseline_early),
                "share_percent_by_week": {
                    week_key(w): round(share(w), 1) for w in baseline + recent
                },
                "weeks_left_out": len(window.weeks) - len(usable),
            },
            summary=(
                f"Late-night share of {stream} logged (23:00-05:00) {wording}: median "
                f"{recent_share:.1f}% over the last {len(recent)} weeks "
                f"({week_key(recent[0])}..{week_key(recent[-1])}), against {baseline_share:.1f}% "
                f"over the {len(baseline)} weeks before. Median {stream} logged 00:00-05:00 "
                f"per night: {recent_early:g} against {baseline_early:g}. "
                f"Window {window_text(window.weeks)}."
            ),
            evidence=evidence,
            assumptions=(
                f"Times are local; a {stream[:-1]} counts as late-night when logged from 23:00 "
                "up to 05:00.",
                f"Weeks with fewer than {min_views_per_week} {stream} logged are left out.",
                "Views logged is a volume, not time watched.",
            ),
        )
    ]

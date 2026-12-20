"""Share of views logged whose video was already viewed in the previous 28 days.

Videos are only ever compared as keyed hashes. Views with no link (empty content hash) cannot be
matched: they are left out and counted.
"""

from __future__ import annotations

import statistics
from collections import Counter
from datetime import date, datetime, timedelta

from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.periods import Period
from ayin.analysis.social.common import split_weeks, stream_window, week_end, window_text
from ayin.analysis.social.data import SocialEvent
from ayin.analysis.timeline import insufficient_data, sample_evidence, trend_points, week_key


def rewatch(
    events: list[SocialEvent],
    *,
    as_of: date,
    stream: str = "views",
    lookback_days: int = 28,
    recent_weeks: int = 4,
    baseline_weeks: int = 8,
    min_baseline_weeks: int = 4,
    min_views_per_week: int = 100,
    share_points: float = 5.0,
) -> list[Finding]:
    """Weekly share of linked views seen within `lookback_days` before: last weeks vs before."""
    window = stream_window(events, stream, as_of)
    if window is None:
        return []
    look = timedelta(days=lookback_days)
    last_seen: dict[str, datetime] = {}
    hashed: Counter[date] = Counter()
    again: Counter[date] = Counter()
    again_events: dict[date, list[SocialEvent]] = {}
    without_link = 0
    for e in window.events:
        if not e.content:
            without_link += 1
            continue
        monday = e.day - timedelta(days=e.day.weekday())
        hashed[monday] += 1
        seen = last_seen.get(e.content)
        if seen is not None and e.local - seen <= look:
            again[monday] += 1
            again_events.setdefault(monday, []).append(e)
        last_seen[e.content] = e.local
    # A week needs its whole look-back inside the stream's data, and enough matchable views.
    full_lookback = [w for w in window.weeks if w - look >= window.first_day]
    usable = [w for w in full_lookback if hashed[w] >= min_views_per_week]
    split = split_weeks(
        usable, recent=recent_weeks, baseline=baseline_weeks, min_baseline=min_baseline_weeks
    )
    if split is None:
        return [
            insufficient_data(
                f"social_rewatch_{stream}",
                f"the share of {stream} seen again within {lookback_days} days",
                period=Period(window.first_day, window.as_of),
                have={
                    "complete_weeks_with_full_lookback_and_enough_views": len(usable),
                    "complete_weeks": len(window.weeks),
                },
                need={
                    "complete_weeks_with_full_lookback_and_enough_views": (
                        recent_weeks + min_baseline_weeks
                    )
                },
            )
        ]
    recent, baseline = split

    def share(week: date) -> float:
        return 100 * again[week] / hashed[week]

    recent_share = statistics.median(share(w) for w in recent)
    baseline_share = statistics.median(share(w) for w in baseline)
    trend = trend_points(recent_share, baseline_share, share_points)
    wording = {"up": "is up", "down": "is down", "steady": "is steady"}[trend]
    sample = [e for w in recent for e in again_events.get(w, [])]
    return [
        make_finding(
            "social_rewatch",
            {"stream": stream, "as_of_week": week_key(recent[-1])},
            period=Period(recent[0], week_end(recent[-1])),
            currency=None,
            numbers={
                "stream": stream,
                "window": window_text(window.weeks),
                "lookback_days": lookback_days,
                "trend": trend,
                "recent_weeks": [week_key(w) for w in recent],
                "baseline_weeks": [week_key(w) for w in baseline],
                "recent_median_share_percent": round(recent_share, 1),
                "baseline_median_share_percent": round(baseline_share, 1),
                "share_percent_by_week": {
                    week_key(w): round(share(w), 1) for w in baseline + recent
                },
                "views_without_link": without_link,
                "weeks_left_out": len(window.weeks) - len(usable),
            },
            summary=(
                f"Share of {stream} logged that repeat a video already viewed in the previous "
                f"{lookback_days} days {wording}: median {recent_share:.1f}% over the last "
                f"{len(recent)} weeks ({week_key(recent[0])}..{week_key(recent[-1])}), against "
                f"{baseline_share:.1f}% over the {len(baseline)} weeks before. "
                f"{without_link} views without a link could not be matched. "
                f"Window {window_text(window.weeks)}."
            ),
            evidence=sample_evidence(sample),
            assumptions=(
                "Videos are compared by keyed hash of their link; the link itself is never kept.",
                f"A week counts only with its full {lookback_days}-day look-back inside the "
                f"stream's data and at least {min_views_per_week} views with a link.",
                "Views logged is a volume, not time watched.",
            ),
        )
    ]

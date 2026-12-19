"""Views logged per day, and weeks with unusually low volume.

"Views logged" is the number of entries in the export's view history. It says nothing about
time watched: a view has no duration.
"""

from __future__ import annotations

import statistics
from collections import Counter
from datetime import date, timedelta

from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.periods import Period
from ayin.analysis.social.common import split_weeks, stream_window, week_end, window_text
from ayin.analysis.social.data import SocialEvent
from ayin.analysis.timeline import insufficient_data, sample_evidence, trend_ratio, week_key


def daily_volume(
    events: list[SocialEvent],
    *,
    as_of: date,
    stream: str = "views",
    recent_weeks: int = 4,
    baseline_weeks: int = 8,
    min_baseline_weeks: int = 4,
    trend_threshold: float = 0.20,
    quiet_fraction: float = 0.40,
    min_weeks_for_quiet: int = 6,
) -> list[Finding]:
    """Median views logged per day, recent weeks against the weeks before; low-volume weeks."""
    window = stream_window(events, stream, as_of)
    if window is None:
        return []
    split = split_weeks(
        window.weeks, recent=recent_weeks, baseline=baseline_weeks, min_baseline=min_baseline_weeks
    )
    if split is None:
        return [
            insufficient_data(
                f"social_daily_volume_{stream}",
                f"the {stream} volume trend",
                period=Period(window.first_day, window.as_of),
                have={"complete_weeks": len(window.weeks), "events": len(window.events)},
                need={"complete_weeks": recent_weeks + min_baseline_weeks},
            )
        ]
    recent, baseline = split
    per_day = Counter(e.day for e in window.events)

    def days_of(weeks: list[date]) -> list[int]:
        return [per_day[w + timedelta(days=i)] for w in weeks for i in range(7)]

    recent_median = statistics.median(days_of(recent))
    baseline_median = statistics.median(days_of(baseline))
    trend = trend_ratio(recent_median, baseline_median, trend_threshold)
    by_week = {
        week_key(w): sum(per_day[w + timedelta(days=i)] for i in range(7)) for w in window.weeks
    }
    wording = {"up": "is up", "down": "is down", "steady": "is steady"}[trend]
    recent_events = window.in_weeks(recent)
    findings = [
        make_finding(
            "social_daily_volume",
            {"stream": stream, "as_of_week": week_key(recent[-1])},
            period=Period(recent[0], week_end(recent[-1])),
            currency=None,
            numbers={
                "stream": stream,
                "window": window_text(window.weeks),
                "trend": trend,
                "recent_weeks": [week_key(w) for w in recent],
                "baseline_weeks": [week_key(w) for w in baseline],
                "recent_median_per_day": float(recent_median),
                "baseline_median_per_day": float(baseline_median),
                "by_week": {k: by_week[k] for k in (week_key(w) for w in baseline + recent)},
            },
            summary=(
                f"Volume of {stream} logged per day {wording}: median "
                f"{_n(recent_median)} a day over the last {len(recent)} weeks "
                f"({week_key(recent[0])}..{week_key(recent[-1])}), against {_n(baseline_median)} "
                f"over the {len(baseline)} weeks before. Window {window_text(window.weeks)}."
            ),
            evidence=sample_evidence(recent_events),
            assumptions=(
                f"{stream.capitalize()} logged counts entries in the export; it is a volume, "
                "not time watched.",
                "Only complete ISO weeks are used; days without entries count as 0.",
            ),
        )
    ]
    if len(window.weeks) >= min_weeks_for_quiet:
        typical = statistics.median(by_week.values())
        for monday in window.weeks:
            total = by_week[week_key(monday)]
            if typical > 0 and total < quiet_fraction * typical:
                findings.append(
                    make_finding(
                        "social_quiet_week",
                        {"stream": stream, "week": week_key(monday)},
                        period=Period(monday, week_end(monday)),
                        currency=None,
                        numbers={
                            "stream": stream,
                            "week": week_key(monday),
                            "views": total,
                            "median_week_views": float(typical),
                            "percent_of_median": round(100 * total / typical),
                            "window": window_text(window.weeks),
                        },
                        summary=(
                            f"Low-volume week: {week_key(monday)} had {total:,} {stream} logged, "
                            f"{round(100 * total / typical)}% of the median week "
                            f"({_n(typical)}, weeks {window_text(window.weeks)})."
                        ),
                        evidence=sample_evidence(window.in_weeks([monday])),
                        assumptions=(
                            f"A low-volume week has under {round(quiet_fraction * 100)}% of the "
                            "median week's entries; no cause is implied.",
                        ),
                    )
                )
    return findings


def _n(value: float) -> str:
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.1f}"

"""Followers and following added per complete month.

Both lists are snapshots of who is still there (people who unfollowed are gone), so older months
look smaller than they were. Each list is judged inside its own window.
"""

from __future__ import annotations

import statistics
from collections import Counter
from datetime import date, timedelta

from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.periods import Period
from ayin.analysis.social.common import stream_window
from ayin.analysis.social.data import SocialEvent
from ayin.analysis.timeline import insufficient_data, sample_evidence, trend_ratio

STREAMS = ("followers", "following")


def _next_month(day: date) -> date:
    return (day.replace(day=1) + timedelta(days=32)).replace(day=1)


def _month_key(first: date) -> str:
    return f"{first.year}-{first.month:02d}"


def complete_months(first_day: date, complete_through: date) -> list[date]:
    """First days of the calendar months wholly inside [first_day, complete_through]."""
    months = []
    month = first_day if first_day.day == 1 else _next_month(first_day)
    while _next_month(month) - timedelta(days=1) <= complete_through:
        months.append(month)
        month = _next_month(month)
    return months


def network_growth(
    events: list[SocialEvent],
    *,
    as_of: date,
    recent_months: int = 3,
    baseline_months: int = 6,
    min_months: int = 6,
    change: float = 0.30,
    min_additions: int = 10,
    quiet_days: int = 60,
) -> list[Finding]:
    findings: list[Finding] = []
    for stream in STREAMS:
        findings += _one(
            events,
            stream,
            as_of=as_of,
            recent_months=recent_months,
            baseline_months=baseline_months,
            min_months=min_months,
            change=change,
            min_additions=min_additions,
            quiet_days=quiet_days,
        )
    return findings


def _one(
    events: list[SocialEvent],
    stream: str,
    *,
    as_of: date,
    recent_months: int,
    baseline_months: int,
    min_months: int,
    change: float,
    min_additions: int,
    quiet_days: int,
) -> list[Finding]:
    window = stream_window(events, stream, as_of)
    if window is None:
        return []
    # The lists end where the whole export ends: a list with nothing added lately has zeros.
    export_end = max(e.day for e in events if e.day <= as_of)
    goes_on = any(e.day > as_of for e in events)
    through = as_of if goes_on else export_end - timedelta(days=1)
    months = complete_months(window.first_day, through)
    quiet_since = (
        window.last_day.isoformat() if (export_end - window.last_day).days > quiet_days else None
    )
    quiet_text = f" No new {stream} since {quiet_since}." if quiet_since else ""
    quiet = {"extra_numbers": {"no_new_since": quiet_since}, "extra_text": quiet_text}
    if len(months) < min_months:
        return [
            insufficient_data(
                f"social_network_growth_{stream}",
                f"{stream} added per month",
                period=Period(window.first_day, window.as_of),
                have={"complete_months": len(months), "records": len(window.events)},
                need={"complete_months": min_months},
                **quiet,
            )
        ]
    added: Counter[date] = Counter(e.day.replace(day=1) for e in window.events)
    recent = months[-recent_months:]
    baseline = months[:-recent_months][-baseline_months:]
    total_added = sum(added[m] for m in recent + baseline)
    if total_added < min_additions:
        return [
            insufficient_data(
                f"social_network_growth_{stream}",
                f"{stream} added per month",
                period=Period(window.first_day, window.as_of),
                have={
                    "additions_in_recent_and_baseline_months": total_added,
                    "complete_months": len(months),
                },
                need={"additions_in_recent_and_baseline_months": min_additions},
                **quiet,
            )
        ]
    recent_mean = statistics.mean(added[m] for m in recent)
    baseline_mean = statistics.mean(added[m] for m in baseline)
    trend = trend_ratio(recent_mean, baseline_mean, change)
    wording = {"up": "is up", "down": "is down", "steady": "is steady"}[trend]
    first_m, last_m = months[0], months[-1]
    recent_set = set(recent)
    sample = [e for e in window.events if e.day.replace(day=1) in recent_set]
    return [
        make_finding(
            "social_network_growth",
            {"stream": stream, "as_of_month": _month_key(recent[-1])},
            period=Period(recent[0], _next_month(recent[-1]) - timedelta(days=1)),
            currency=None,
            numbers={
                "stream": stream,
                "window": f"{_month_key(first_m)}..{_month_key(last_m)}",
                "trend": trend,
                "recent_months": [_month_key(m) for m in recent],
                "baseline_months": [_month_key(m) for m in baseline],
                "recent_mean_added_per_month": round(recent_mean, 1),
                "baseline_mean_added_per_month": round(baseline_mean, 1),
                "added_by_month": {_month_key(m): added[m] for m in baseline + recent},
                "change_threshold_percent": round(change * 100),
                "last_addition": window.last_day.isoformat(),
                "export_end": export_end.isoformat(),
                "no_new_since": quiet_since,
            },
            summary=(
                f"{stream.capitalize()} added per month {wording}: on average "
                f"{recent_mean:.1f} over the last {len(recent)} months "
                f"({_month_key(recent[0])}..{_month_key(recent[-1])}), against "
                f"{baseline_mean:.1f} over the {len(baseline)} months before. "
                f"Window {_month_key(first_m)}..{_month_key(last_m)}.{quiet_text}"
            ),
            evidence=sample_evidence(sample),
            assumptions=(
                f"The {stream} list is a snapshot of who is still there today: people who left "
                "are missing, so older months are undercounted.",
                "Only complete calendar months count; the month of the first record is skipped.",
                "Names are never read, only the dates they were added.",
            ),
        )
    ]

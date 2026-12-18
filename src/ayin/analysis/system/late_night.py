"""Late nights: sessions overlapping a night window, and their trend over recent weeks."""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.periods import Period, month_key
from ayin.analysis.system.data import SysEvent
from ayin.analysis.system.sessions import Session, build_sessions, minutes_per_day
from ayin.analysis.system.weeks import (
    clock_text,
    complete_weeks,
    insufficient_data,
    week_key,
    week_start,
)


def night_minutes(
    sessions: list[Session], night_start: time, night_end: time
) -> dict[date, int]:
    """Minutes on inside each night window, keyed by the evening the night starts on."""
    per_night: dict[date, int] = defaultdict(int)
    for session in sessions:
        evening = session.start_local.date() - timedelta(days=1)
        while evening <= session.end_local.date():
            window_start = datetime.combine(evening, night_start)
            end_day = evening + timedelta(days=1) if night_end <= night_start else evening
            window_end = datetime.combine(end_day, night_end)
            overlap = min(session.end_local, window_end) - max(session.start_local, window_start)
            if overlap.total_seconds() > 0:
                per_night[evening] += int(overlap.total_seconds() // 60)
            evening += timedelta(days=1)
    return dict(sorted(per_night.items()))


def late_night(
    events: list[SysEvent],
    *,
    as_of: date,
    night_start: time = time(23, 0),
    night_end: time = time(5, 0),
    min_late_minutes: int = 15,
    recent_weeks: int = 3,
    baseline_weeks: int = 8,
    min_baseline_weeks: int = 4,
    min_increase_nights: int = 2,
) -> list[Finding]:
    """Nights per week with the computer on in the night window: recent weeks vs earlier ones.

    Only complete weeks with some use count: a week with no use at all is no
    data, not a week without late nights.
    """
    sessions = build_sessions(events, as_of=as_of)
    if not sessions:
        return []
    window = f"{clock_text(night_start.hour * 60 + night_start.minute)}-" + clock_text(
        night_end.hour * 60 + night_end.minute
    )
    late = {
        evening: minutes
        for evening, minutes in night_minutes(sessions, night_start, night_end).items()
        if minutes >= min_late_minutes and evening <= as_of
    }
    used_weeks = {week_start(day) for day, minutes in minutes_per_day(sessions).items() if minutes}
    first_day = min(e.day for e in events)
    weeks = [w for w in complete_weeks(first_day, as_of) if w in used_weeks]

    nights_by_week = {w: sum(1 for evening in late if week_start(evening) == w) for w in weeks}
    minutes_by_week = {
        w: sum(m for evening, m in late.items() if week_start(evening) == w) for w in weeks
    }
    by_month: dict[str, int] = defaultdict(int)
    for evening in late:
        by_month[month_key(evening)] += 1

    period = Period(first_day, as_of)
    needed = recent_weeks + min_baseline_weeks
    if len(weeks) < needed:
        return [
            insufficient_data(
                "late_night",
                "the late-night trend",
                period=period,
                have={"complete_weeks_with_use": len(weeks)},
                need={"complete_weeks_with_use": needed},
            )
        ]

    recent = weeks[-recent_weeks:]
    baseline = weeks[:-recent_weeks][-baseline_weeks:]
    recent_median = statistics.median(nights_by_week[w] for w in recent)
    baseline_median = statistics.median(nights_by_week[w] for w in baseline)
    if recent_median >= baseline_median + min_increase_nights:
        trend = "up"
    elif recent_median <= baseline_median - min_increase_nights:
        trend = "down"
    else:
        trend = "flat"

    recent_start = recent[0]
    recent_end = recent[-1] + timedelta(days=6)
    evidence = [
        s.start_event.event_id
        for s in sessions
        if any(
            recent_start <= evening <= recent_end and minutes >= min_late_minutes
            for evening, minutes in night_minutes([s], night_start, night_end).items()
        )
    ]
    wording = {"up": "are up", "down": "are down", "flat": "are steady"}[trend]
    summary = (
        f"Late nights (computer on during {window}) {wording}: median "
        f"{_count(recent_median)} nights a week over the last {len(recent)} weeks "
        f"({week_key(recent[0])}..{week_key(recent[-1])}), against {_count(baseline_median)} "
        f"over the {len(baseline)} weeks before."
    )
    return [
        make_finding(
            "late_night",
            {"window": window, "as_of_week": week_key(recent[-1])},
            period=Period(recent_start, recent_end),
            currency=None,
            numbers={
                "window": window,
                "trend": trend,
                "recent_weeks": [week_key(w) for w in recent],
                "baseline_weeks": [week_key(w) for w in baseline],
                "recent_median_nights": float(recent_median),
                "baseline_median_nights": float(baseline_median),
                "nights_by_week": {week_key(w): nights_by_week[w] for w in baseline + recent},
                "late_minutes_by_week": {
                    week_key(w): minutes_by_week[w] for w in baseline + recent
                },
                "late_nights_by_month": dict(sorted(by_month.items())),
            },
            summary=summary,
            evidence=evidence,
            assumptions=(
                "A late night is an evening when the computer was on for at least "
                f"{min_late_minutes} minutes during {window}; on is not the same as in use.",
                "Weeks with no use at all are left out of both periods.",
            ),
        )
    ]


def _count(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"

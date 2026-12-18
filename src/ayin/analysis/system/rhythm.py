"""Rhythm drift: the weekly median time the computer is first switched on, shifting."""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.periods import Period
from ayin.analysis.system.data import SysEvent
from ayin.analysis.system.sessions import build_sessions
from ayin.analysis.system.weeks import (
    clock_text,
    complete_weeks,
    insufficient_data,
    week_key,
    week_start,
)


def first_on_minutes(events: list[SysEvent], *, as_of: date, day_boundary: time) -> dict[date, int]:
    """Per day, minutes after midnight of the first session start.

    A day runs from `day_boundary` to the next day's boundary, so a session
    started at 01:00 belongs to the evening before (and counts as 25:00).
    """
    boundary = timedelta(hours=day_boundary.hour, minutes=day_boundary.minute)
    first: dict[date, int] = {}
    for session in build_sessions(events, as_of=as_of):
        day = (session.start_local - boundary).date()
        midnight = datetime.combine(day, time(0))
        minutes = int((session.start_local - midnight).total_seconds() // 60)
        if day not in first or minutes < first[day]:
            first[day] = minutes
    return dict(sorted(first.items()))


def rhythm_drift(
    events: list[SysEvent],
    *,
    as_of: date,
    day_boundary: time = time(5, 0),
    recent_weeks: int = 3,
    baseline_weeks: int = 8,
    min_weeks: int = 6,
    min_days_per_week: int = 3,
    min_shift_minutes: int = 60,
) -> list[Finding]:
    """A finding only when the recent weekly median first-on time moved by
    >= `min_shift_minutes` against the weeks before; nothing when it is steady."""
    if not events:
        return []
    first_on = first_on_minutes(events, as_of=as_of, day_boundary=day_boundary)
    per_week: dict[date, list[int]] = defaultdict(list)
    for day, minutes in first_on.items():
        per_week[week_start(day)].append(minutes)

    first_day = min(e.day for e in events)
    weeks = [
        w
        for w in complete_weeks(first_day, as_of)
        if len(per_week.get(w, [])) >= min_days_per_week
    ]
    period = Period(first_day, as_of)
    if len(weeks) < min_weeks:
        return [
            insufficient_data(
                "rhythm_drift",
                "rhythm drift",
                period=period,
                have={"weeks_with_enough_days": len(weeks)},
                need={"weeks_with_enough_days": min_weeks},
            )
        ]

    weekly = {w: int(statistics.median(per_week[w])) for w in weeks}
    recent = weeks[-recent_weeks:]
    baseline = weeks[:-recent_weeks][-baseline_weeks:]
    recent_median = int(statistics.median(weekly[w] for w in recent))
    baseline_median = int(statistics.median(weekly[w] for w in baseline))
    shift = recent_median - baseline_median
    if abs(shift) < min_shift_minutes:
        return []

    direction = "later" if shift > 0 else "earlier"
    hours, minutes = divmod(abs(shift), 60)
    amount = f"{hours}h{minutes:02d}" if hours else f"{minutes} minutes"
    return [
        make_finding(
            "rhythm_drift",
            {"as_of_week": week_key(recent[-1])},
            period=Period(recent[0], recent[-1] + timedelta(days=6)),
            currency=None,
            numbers={
                "direction": direction,
                "shift_minutes": shift,
                "recent_median_minutes": recent_median,
                "baseline_median_minutes": baseline_median,
                "recent_weeks": [week_key(w) for w in recent],
                "baseline_weeks": [week_key(w) for w in baseline],
                "weekly_median_minutes": {week_key(w): weekly[w] for w in baseline + recent},
            },
            summary=(
                f"The computer is first switched on {amount} {direction} than before: "
                f"around {clock_text(recent_median)} over the last {len(recent)} weeks, "
                f"against {clock_text(baseline_median)} over the {len(baseline)} weeks before."
            ),
            evidence=(),
            assumptions=(
                f"A day runs from {clock_text(day_boundary.hour * 60 + day_boundary.minute)} "
                "to the same time the next day, so a session after midnight belongs to "
                "the evening before.",
                f"Only weeks with at least {min_days_per_week} days of use count.",
            ),
        )
    ]

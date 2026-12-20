"""Daily features from the social data, for comparing with check-ins.

A day runs from 05:00 to 05:00 (local), so a night belongs to the day it started. A day is
only given a feature when the stream's data covers the whole day: the first and last days of
an export may be partial. A missing feature is missing, never zero.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta

from ayin.analysis.social.common import is_night
from ayin.analysis.social.data import SocialEvent
from ayin.analysis.social.rhythm import longest_quiet_gap
from ayin.analysis.social.sessions import build_sessions
from ayin.checkins import DAY_START_HOUR

VIEWS_LOGGED = "views_logged"
LATE_NIGHT_SHARE = "late_night_share"
SESSION_MINUTES = "session_minutes"
QUIET_GAP_START = "quiet_gap_start"
DM_LATE_SENT = "dm_late_sent"
FEATURES = (VIEWS_LOGGED, LATE_NIGHT_SHARE, SESSION_MINUTES, QUIET_GAP_START, DM_LATE_SENT)

LABELS = {
    VIEWS_LOGGED: "views logged",
    LATE_NIGHT_SHARE: "the late-night share of views logged",
    SESSION_MINUTES: "estimated session minutes",
    QUIET_GAP_START: "the start of the longest quiet gap",
    DM_LATE_SENT: "messages sent late at night",
}


def day_of(moment: datetime) -> date:
    """The 05:00-to-05:00 day a local moment belongs to."""
    return (moment - timedelta(hours=DAY_START_HOUR)).date()


def _complete_days(moments: list[datetime]) -> list[date]:
    """Days whose whole 05:00-05:00 window lies inside the stream's first and last moment."""
    if not moments:
        return []
    first, last = moments[0], moments[-1]
    day = day_of(first)
    days = []
    while True:
        start = datetime.combine(day, time(DAY_START_HOUR))
        end = start + timedelta(days=1)
        if end > last:
            return days
        if start >= first:
            days.append(day)
        day += timedelta(days=1)


def daily_features(
    events: list[SocialEvent],
    *,
    min_views: int = 20,
    session_gap_minutes: int = 10,
) -> dict[date, dict[str, float]]:
    """{day: {feature: value}} for the days each feature can be computed on."""
    views = sorted((e for e in events if e.stream == "views"), key=lambda e: (e.utc, e.dedup_key))
    dm_sent = sorted(
        (e for e in events if e.stream == "dm" and e.direction == "sent"), key=lambda e: e.utc
    )
    dm_any = sorted(e.local for e in events if e.stream == "dm")
    active = {day_of(e.local) for e in events}  # a day with no social event at all is missing
    out: dict[date, dict[str, float]] = defaultdict(dict)

    view_times = [e.local for e in views]
    view_times.sort()
    per_day = Counter(day_of(t) for t in view_times)
    night = Counter(day_of(t) for t in view_times if is_night(t.hour))
    minutes: Counter[date] = Counter()
    for session in build_sessions(views, session_gap_minutes):
        minutes[day_of(session.start)] += session.minutes
    for day in (d for d in _complete_days(view_times) if d in active):
        out[day][VIEWS_LOGGED] = float(per_day[day])
        out[day][SESSION_MINUTES] = float(minutes[day])
        if per_day[day] >= min_views:
            out[day][LATE_NIGHT_SHARE] = 100 * night[day] / per_day[day]
        gap = longest_quiet_gap(view_times, day, min_views=min_views)
        if gap is not None:
            out[day][QUIET_GAP_START] = float(gap[0])

    late_dm = Counter(day_of(e.local) for e in dm_sent if is_night(e.local.hour))
    for day in (d for d in _complete_days(dm_any) if d in active):
        out[day][DM_LATE_SENT] = float(late_dm[day])
    return dict(out)


def has_view_day(features: dict[date, dict[str, float]], day: date) -> bool:
    return VIEWS_LOGGED in features.get(day, {})

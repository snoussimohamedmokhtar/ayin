"""Viewing sessions, estimated from the gaps between views logged.

The export has no durations. A session is a run of views where no gap is longer than
`gap_minutes`; its estimated minutes are last view - first view + 1. These are estimates, not
time watched.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.periods import Period
from ayin.analysis.social.common import split_weeks, stream_window, week_end, window_text
from ayin.analysis.social.data import SocialEvent
from ayin.analysis.timeline import (
    insufficient_data,
    sample_evidence,
    trend_ratio,
    week_key,
)


@dataclass(frozen=True)
class Session:
    events: tuple[SocialEvent, ...]

    @property
    def start(self) -> datetime:
        return self.events[0].local

    @property
    def day(self) -> date:
        return self.events[0].day

    @property
    def week(self) -> date:
        return self.day - timedelta(days=self.day.weekday())

    @property
    def minutes(self) -> int:
        return int((self.events[-1].utc - self.events[0].utc).total_seconds()) // 60 + 1


def build_sessions(events: list[SocialEvent], gap_minutes: int) -> list[Session]:
    """Sessions from events already in time order."""
    sessions: list[list[SocialEvent]] = []
    for event in events:
        if sessions and (event.utc - sessions[-1][-1].utc).total_seconds() <= gap_minutes * 60:
            sessions[-1].append(event)
        else:
            sessions.append([event])
    return [Session(tuple(group)) for group in sessions]


def _per_week(sessions: list[Session], weeks: list[date], keep=lambda s: True) -> list[int]:
    counts = dict.fromkeys(weeks, 0)
    for s in sessions:
        if s.week in counts and keep(s):
            counts[s.week] += 1
    return [counts[w] for w in weeks]


def _word(trend: str) -> str:
    return {"up": "is up", "down": "is down", "steady": "is steady"}[trend]


def sessions(
    events: list[SocialEvent],
    *,
    as_of: date,
    stream: str = "views",
    gap_minutes: int = 10,
    check_gap_minutes: int = 5,
    long_minutes: int = 120,
    recent_weeks: int = 4,
    baseline_weeks: int = 8,
    min_baseline_weeks: int = 4,
    change: float = 0.20,
    long_change: float = 0.50,
    min_long_sessions: int = 5,
) -> list[Finding]:
    """`social_sessions` (count and length) and `social_long_session` (long ones per week)."""
    window = stream_window(events, stream, as_of)
    if window is None:
        return []
    split = split_weeks(
        window.weeks, recent=recent_weeks, baseline=baseline_weeks, min_baseline=min_baseline_weeks
    )
    if split is None:
        return [
            insufficient_data(
                f"social_{name}_{stream}",
                label,
                period=Period(window.first_day, window.as_of),
                have={"complete_weeks": len(window.weeks), "events": len(window.events)},
                need={"complete_weeks": recent_weeks + min_baseline_weeks},
            )
            for name, label in (
                ("sessions", f"estimated {stream} sessions per week"),
                ("long_session", f"long {stream} sessions per week"),
            )
        ]
    recent, baseline = split
    main = build_sessions(window.events, gap_minutes)
    check = build_sessions(window.events, check_gap_minutes)

    def per_week_median(found: list[Session], weeks: list[date]) -> float:
        return statistics.median(_per_week(found, weeks))

    def minutes_median(found: list[Session], weeks: list[date]) -> float:
        wanted = set(weeks)
        values = [s.minutes for s in found if s.week in wanted]
        return statistics.median(values) if values else 0

    r_count, b_count = per_week_median(main, recent), per_week_median(main, baseline)
    r_check, b_check = per_week_median(check, recent), per_week_median(check, baseline)
    trend = trend_ratio(r_count, b_count, change)
    trend_check = trend_ratio(r_check, b_check, change)
    robust = trend == trend_check
    r_len, b_len = minutes_median(main, recent), minutes_median(main, baseline)
    len_trend = trend_ratio(r_len, b_len, change)
    period = Period(recent[0], week_end(recent[-1]))
    recent_set = set(recent)
    recent_sessions = [s for s in main if s.week in recent_set]
    noun = stream[:-1] if stream.endswith("s") else stream
    common = {"stream": stream, "window": window_text(window.weeks)}
    weeks_text = f"({week_key(recent[0])}..{week_key(recent[-1])})"

    found = [
        make_finding(
            "social_sessions",
            {"stream": stream, "as_of_week": week_key(recent[-1])},
            period=period,
            currency=None,
            numbers={
                **common,
                "trend": trend,
                "robust": robust,
                "gap_minutes": gap_minutes,
                "check_gap_minutes": check_gap_minutes,
                "recent_weeks": [week_key(w) for w in recent],
                "baseline_weeks": [week_key(w) for w in baseline],
                "recent_sessions_per_week": r_count,
                "baseline_sessions_per_week": b_count,
                "check_trend": trend_check,
                "recent_sessions_per_week_at_check_gap": r_check,
                "baseline_sessions_per_week_at_check_gap": b_check,
                "recent_median_estimated_minutes": r_len,
                "baseline_median_estimated_minutes": b_len,
                "length_trend": len_trend,
            },
            summary=(
                f"Estimated {noun} sessions per week {_word(trend)}: median {r_count:g} over the "
                f"last {len(recent)} weeks {weeks_text}, against {b_count:g} over the "
                f"{len(baseline)} weeks before (gap limit {gap_minutes} min). At "
                f"{check_gap_minutes} min: {r_check:g} against {b_check:g} "
                f"({'same direction, robust' if robust else 'different direction, not robust'}). "
                f"Median estimated session length {r_len:g} against {b_len:g} minutes. "
                f"Window {window_text(window.weeks)}."
            ),
            evidence=sample_evidence([s.events[0] for s in recent_sessions]),
            assumptions=(
                f"A session is views with no gap over {gap_minutes} minutes; estimated minutes = "
                "last view - first view + 1. The export has no durations: these are estimates, "
                "not time watched.",
                "Sessions are counted in the week they start.",
            ),
        )
    ]

    def is_long(s: Session) -> bool:
        return s.minutes >= long_minutes

    r_long = statistics.mean(_per_week(main, recent, is_long))
    b_long = statistics.mean(_per_week(main, baseline, is_long))
    r_total = sum(_per_week(main, recent, is_long))
    b_total = sum(_per_week(main, baseline, is_long))
    too_few = r_total + b_total < min_long_sessions
    long_trend = "too_few" if too_few else trend_ratio(r_long, b_long, long_change)
    longest = sorted((s for s in recent_sessions), key=lambda s: (-s.minutes, s.events[0].utc))[:3]
    longest_numbers = [{"date": s.day.isoformat(), "estimated_minutes": s.minutes} for s in longest]
    found.append(
        make_finding(
            "social_long_session",
            {"stream": stream, "as_of_week": week_key(recent[-1])},
            period=period,
            currency=None,
            numbers={
                **common,
                "trend": long_trend,
                "gap_minutes": gap_minutes,
                "long_session_minutes": long_minutes,
                "recent_weeks": [week_key(w) for w in recent],
                "baseline_weeks": [week_key(w) for w in baseline],
                "recent_long_sessions_per_week": round(r_long, 2),
                "baseline_long_sessions_per_week": round(b_long, 2),
                "recent_long_sessions": r_total,
                "baseline_long_sessions": b_total,
                "min_long_sessions": min_long_sessions,
                "longest_recent_sessions": longest_numbers,
                "change_threshold_percent": round(long_change * 100),
            },
            summary=(
                (
                    f"Too few long sessions to call a trend: {r_total} of {long_minutes} "
                    f"estimated minutes or more in the last {len(recent)} weeks {weeks_text}, "
                    f"{b_total} in the {len(baseline)} weeks before (at least "
                    f"{min_long_sessions} in total are needed). "
                    if too_few
                    else f"Estimated {noun} sessions of {long_minutes} minutes or more "
                    f"{_word(long_trend)}: {r_long:.2f} per week over the last {len(recent)} "
                    f"weeks {weeks_text}, against {b_long:.2f} over the {len(baseline)} weeks "
                    "before. "
                )
                + "Longest in the last weeks: "
                + (
                    ", ".join(
                        f"{n['date']} ({n['estimated_minutes']} min)" for n in longest_numbers
                    )
                    or "none"
                )
                + f". Window {window_text(window.weeks)}."
            ),
            evidence=sample_evidence([e for s in longest for e in s.events]),
            assumptions=(
                f"Sessions use a {gap_minutes}-minute gap limit; a long session is "
                f"{long_minutes} estimated minutes or more. Estimates, not time watched.",
                "With few long sessions a weekly mean moves a lot; the change threshold is "
                f"{round(long_change * 100)}%.",
            ),
        )
    )
    return found

"""Computer-on sessions (boot/wake to shutdown/sleep), time on per day, gaps without use.

The event log records power state, not presence: "on" means the computer was
running, not that someone was using it.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.periods import Period, complete_months, month_key, month_period
from ayin.analysis.system.data import SysEvent, sort_key
from ayin.analysis.system.weeks import minutes_text, week_key, week_start
from ayin.connectors.winlog_mapping import SESSION_ENDS, SESSION_STARTS

# An unexpected-shutdown event this soon after a boot explains why the previous
# session had no clean end (Kernel-Power 41 is logged during the next boot).
UNEXPECTED_LINK = timedelta(minutes=10)
EXACT_ENDS = ("shutdown", "sleep")


@dataclass(frozen=True)
class Session:
    start_local: datetime
    end_local: datetime
    start_utc: datetime
    end_utc: datetime
    start_event: SysEvent
    end_event: SysEvent | None  # None when the end is estimated
    # 'shutdown' | 'sleep' | 'unexpected' (power lost) | 'missing' (no end marker,
    # closed at the last event seen) | 'open' (still running at the end of the data)
    end_kind: str

    @property
    def estimated(self) -> bool:
        return self.end_kind not in EXACT_ENDS

    @property
    def minutes(self) -> int:
        return int((self.end_utc - self.start_utc).total_seconds() // 60)


def build_sessions(events: list[SysEvent], *, as_of: date) -> list[Session]:
    """Sessions from events up to the end of `as_of` (local), in time order.

    Events before the first boot/wake are ignored (the data may start mid-session),
    as are events while no session is open (e.g. logged during sleep).
    """
    ordered = sorted((e for e in events if e.day <= as_of), key=sort_key)
    unexpected_at = [e.utc for e in ordered if e.type == "unexpected_shutdown"]
    sessions: list[Session] = []
    start: SysEvent | None = None
    last_seen: SysEvent | None = None

    def close(end: SysEvent, kind: str, exact: bool) -> None:
        sessions.append(
            Session(
                start_local=start.local,
                end_local=end.local,
                start_utc=start.utc,
                end_utc=end.utc,
                start_event=start,
                end_event=end if exact else None,
                end_kind=kind,
            )
        )

    for event in ordered:
        if event.type in SESSION_STARTS:
            if start is not None:
                explained = event.type == "boot" and any(
                    event.utc <= moment <= event.utc + UNEXPECTED_LINK for moment in unexpected_at
                )
                close(last_seen, "unexpected" if explained else "missing", exact=False)
            start = last_seen = event
        elif start is None:
            continue
        elif event.type in SESSION_ENDS:
            close(event, event.type, exact=True)
            start = last_seen = None
        else:
            last_seen = event
    if start is not None:
        close(last_seen, "open", exact=False)
    return sessions


def minutes_per_day(sessions: list[Session]) -> dict[date, int]:
    """Minutes on per local calendar day; sessions are split at local midnight."""
    per_day: dict[date, int] = defaultdict(int)
    for session in sessions:
        cursor = session.start_local
        while cursor < session.end_local:
            midnight = datetime.combine(cursor.date() + timedelta(days=1), datetime.min.time())
            segment_end = min(midnight, session.end_local)
            per_day[cursor.date()] += int((segment_end - cursor).total_seconds() // 60)
            cursor = segment_end
        per_day.setdefault(session.start_local.date(), 0)
    return dict(sorted(per_day.items()))


def system_usage(
    events: list[SysEvent], *, as_of: date, coverage_start: date | None = None
) -> list[Finding]:
    """One finding per local month: days on, time on, median per day used, sessions."""
    sessions = build_sessions(events, as_of=as_of)
    if not sessions:
        return []
    daily = minutes_per_day(sessions)
    first_day = coverage_start or min(e.day for e in events)
    complete = set(complete_months(Period(first_day, as_of)))

    findings = []
    for month in sorted({month_key(day) for day in daily if day <= as_of}):
        days = {day: minutes for day, minutes in daily.items() if month_key(day) == month}
        used = [minutes for minutes in days.values() if minutes > 0]
        started = [s for s in sessions if month_key(s.start_local.date()) == month]
        by_week: dict[str, int] = defaultdict(int)
        for day, minutes in days.items():
            by_week[week_key(week_start(day))] += minutes
        total = sum(days.values())
        median = int(statistics.median(used)) if used else 0
        estimated = sum(1 for s in started if s.estimated)
        partial = month not in complete
        days_in_month = month_period(month).end.day
        findings.append(
            make_finding(
                "system_usage",
                {"month": month},
                period=month_period(month),
                currency=None,
                numbers={
                    "month": month,
                    "days_with_use": len(used),
                    "days_in_month": days_in_month,
                    "on_minutes": total,
                    "median_minutes_per_day_used": median,
                    "sessions": len(started),
                    "estimated_sessions": estimated,
                    "minutes_by_week": dict(sorted(by_week.items())),
                    "partial": partial,
                },
                summary=(
                    f"{month}{' (partial month)' if partial else ''}: computer on "
                    f"{len(used)} of {days_in_month} days, {minutes_text(total)} in total, "
                    f"median {minutes_text(median)} on days used; {len(started)} sessions"
                    + (f", {estimated} with an estimated end" if estimated else "")
                    + "."
                ),
                evidence=(s.start_event.event_id for s in started),
            )
        )
    return findings


def usage_gaps(events: list[SysEvent], *, as_of: date, min_gap_days: int = 5) -> list[Finding]:
    """Runs of at least `min_gap_days` days with no session, including one still going on."""
    sessions = build_sessions(events, as_of=as_of)
    used_days = sorted(day for day, minutes in minutes_per_day(sessions).items() if minutes > 0)
    if not used_days:
        return []
    findings = []
    for previous, following in zip(used_days, [*used_days[1:], None], strict=True):
        last_empty = (following - timedelta(days=1)) if following else as_of
        first_empty = previous + timedelta(days=1)
        days = (last_empty - first_empty).days + 1
        if days < min_gap_days:
            continue
        ongoing = following is None
        findings.append(
            make_finding(
                "usage_gap",
                {"first_day": first_empty.isoformat()},
                period=Period(first_empty, last_empty),
                currency=None,
                numbers={
                    "first_day": first_empty.isoformat(),
                    "last_day": last_empty.isoformat(),
                    "days": days,
                    "ongoing": ongoing,
                },
                summary=(
                    f"The computer was not used for {days} days, from {first_empty.isoformat()}"
                    + (f" (still the case on {as_of.isoformat()})." if ongoing
                       else f" to {last_empty.isoformat()}.")
                ),
                evidence=(),
            )
        )
    return findings

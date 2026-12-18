"""Recurring crashes: the same application crashing or hanging repeatedly."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.periods import Period
from ayin.analysis.system.data import SysEvent, sort_key
from ayin.analysis.system.weeks import insufficient_data
from ayin.connectors.winlog_mapping import CRASH_TYPES


def recurring_crashes(
    events: list[SysEvent],
    *,
    as_of: date,
    min_crashes: int = 3,
    min_days: int = 2,
    episode_gap_days: int = 14,
    min_coverage_days: int = 14,
) -> list[Finding]:
    """One finding per episode of an app crashing (or hanging) repeatedly.

    Crashes of one app less than `episode_gap_days` apart form an episode; an
    episode with >= `min_crashes` on >= `min_days` different days is recurring.
    Each episode is its own insight, so dismissing one doesn't hide the next.
    """
    if not events:
        return []
    first_day = min(e.day for e in events)
    coverage_days = (as_of - first_day).days + 1
    if coverage_days < min_coverage_days:
        return [
            insufficient_data(
                "recurring_crashes",
                "repeated crashes",
                period=Period(first_day, as_of),
                have={"days_of_data": max(coverage_days, 0)},
                need={"days_of_data": min_coverage_days},
            )
        ]

    by_app: dict[str, list[SysEvent]] = defaultdict(list)
    for event in sorted(events, key=sort_key):
        if event.type in CRASH_TYPES and event.app and event.day <= as_of:
            by_app[event.app].append(event)

    findings = []
    for app, crashes in sorted(by_app.items()):
        for episode in _episodes(crashes, episode_gap_days):
            days = sorted({e.day for e in episode})
            if len(episode) < min_crashes or len(days) < min_days:
                continue
            first, last = episode[0], episode[-1]
            hangs = sum(1 for e in episode if e.type == "app_hang")
            ongoing = (as_of - last.day).days < episode_gap_days
            what = f"{len(episode) - hangs} crashes" + (f" and {hangs} hangs" if hangs else "")
            findings.append(
                make_finding(
                    "recurring_crash",
                    {"app": app, "first": first.ref},
                    period=Period(first.day, last.day),
                    currency=None,
                    numbers={
                        "app": app,
                        "crashes": len(episode) - hangs,
                        "hangs": hangs,
                        "days": len(days),
                        "first_day": first.day.isoformat(),
                        "last_day": last.day.isoformat(),
                        "ongoing": ongoing,
                    },
                    summary=(
                        f"{app}: {what} on {len(days)} days between {first.day.isoformat()} "
                        f"and {last.day.isoformat()}"
                        + (" (still recent)." if ongoing else ".")
                    ),
                    evidence=(e.event_id for e in episode),
                )
            )
    return findings


def _episodes(crashes: list[SysEvent], gap_days: int) -> list[list[SysEvent]]:
    episodes: list[list[SysEvent]] = []
    for crash in crashes:
        if episodes and crash.day - episodes[-1][-1].day < timedelta(days=gap_days):
            episodes[-1].append(crash)
        else:
            episodes.append([crash])
    return episodes

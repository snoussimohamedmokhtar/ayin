"""ISO weeks (Monday to Sunday, local time) and the shared 'insufficient data' finding."""

from __future__ import annotations

from datetime import date, timedelta

from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.periods import Period


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def week_key(monday: date) -> str:
    year, week, _ = monday.isocalendar()
    return f"{year}-W{week:02d}"


def complete_weeks(coverage_start: date, as_of: date) -> list[date]:
    """Mondays of the weeks lying entirely inside coverage_start..as_of."""
    monday = week_start(coverage_start)
    if monday < coverage_start:
        monday += timedelta(days=7)
    weeks = []
    while monday + timedelta(days=6) <= as_of:
        weeks.append(monday)
        monday += timedelta(days=7)
    return weeks


def minutes_text(minutes: int) -> str:
    hours, rest = divmod(minutes, 60)
    return f"{hours}h{rest:02d}"


def clock_text(minutes_after_midnight: int) -> str:
    hours, minutes = divmod(minutes_after_midnight % (24 * 60), 60)
    return f"{hours:02d}:{minutes:02d}"


def insufficient_data(
    analysis: str, label: str, *, period: Period, have: dict[str, int], need: dict[str, int]
) -> Finding:
    """Counts only, never a conclusion. One per analysis, refreshed by each run."""
    have_text = ", ".join(f"{value} {key.replace('_', ' ')}" for key, value in have.items())
    need_text = ", ".join(f"{value} {key.replace('_', ' ')}" for key, value in need.items())
    return make_finding(
        "insufficient_data",
        {"analysis": analysis},
        period=period,
        currency=None,
        numbers={"analysis": analysis, "have": have, "need": need},
        summary=f"Not enough data for {label} yet: {have_text} (need {need_text}).",
        evidence=(),
    )

"""ISO weeks (Monday to Sunday, local time), trend helpers and the 'insufficient data' finding.

Shared by the system (Windows log) and the social analyzers."""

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
    analysis: str,
    label: str,
    *,
    period: Period,
    have: dict[str, int],
    need: dict[str, int],
    extra_numbers: dict | None = None,
    extra_text: str = "",
) -> Finding:
    """Counts only, never a conclusion. One per analysis, refreshed by each run.

    `extra_numbers` / `extra_text` add a plain fact (not a conclusion) to the finding.
    """
    have_text = ", ".join(f"{value} {key.replace('_', ' ')}" for key, value in have.items())
    need_text = ", ".join(f"{value} {key.replace('_', ' ')}" for key, value in need.items())
    return make_finding(
        "insufficient_data",
        {"analysis": analysis},
        period=period,
        currency=None,
        numbers={"analysis": analysis, "have": have, "need": need, **(extra_numbers or {})},
        summary=f"Not enough data for {label} yet: {have_text} (need {need_text}).{extra_text}",
        evidence=(),
    )


def trend_ratio(recent: float, baseline: float, threshold: float) -> str:
    """'up', 'down' or 'steady' by relative change (threshold 0.2 = 20%)."""
    if baseline == 0:
        return "up" if recent > 0 else "steady"
    change = (recent - baseline) / baseline
    return "up" if change >= threshold else "down" if change <= -threshold else "steady"


def trend_points(recent: float, baseline: float, points: float) -> str:
    """'up', 'down' or 'steady' by absolute difference (same unit as the inputs)."""
    if recent >= baseline + points:
        return "up"
    if recent <= baseline - points:
        return "down"
    return "steady"


def sample_evidence(items: list, limit: int = 50) -> list[int]:
    """Event ids of at most `limit` items, evenly spread (deterministic).

    A finding about 100,000 views must not reference all of them.
    """
    if len(items) <= limit:
        return [item.event_id for item in items]
    step = len(items) / limit
    return [items[int(i * step)].event_id for i in range(limit)]

"""Unexpected shutdowns (power lost, hard reset, crash): counts, trend and clusters.

Windows logs Kernel-Power 41 during the boot after the incident, so the dates
here are when the shutdown was reported, at most one session after it happened.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.periods import Period, month_key
from ayin.analysis.system.data import SysEvent, sort_key
from ayin.analysis.system.sessions import build_sessions, minutes_per_day
from ayin.analysis.system.weeks import complete_weeks, insufficient_data, week_key, week_start

REPORTED_AT_BOOT = (
    "Windows records an unexpected shutdown during the next boot, so each date is when "
    "it was reported, not necessarily when the power went."
)


def unexpected_shutdowns(
    events: list[SysEvent],
    *,
    as_of: date,
    recent_weeks: int = 4,
    min_weeks: int = 4,
    min_events_for_trend: int = 3,
    cluster_days: int = 7,
    cluster_min: int = 2,
) -> list[Finding]:
    """A count/trend finding plus one finding per cluster (>= cluster_min within cluster_days)."""
    if not events:
        return []
    found = sorted(
        (e for e in events if e.type == "unexpected_shutdown" and e.day <= as_of), key=sort_key
    )
    findings = _clusters(found, cluster_days, cluster_min)

    sessions = build_sessions(events, as_of=as_of)
    used = {week_start(day) for day, minutes in minutes_per_day(sessions).items() if minutes}
    first_day = min(e.day for e in events)
    weeks = [w for w in complete_weeks(first_day, as_of) if w in used]
    period = Period(first_day, as_of)
    needed = recent_weeks + min_weeks
    if len(weeks) < needed:
        findings.append(
            insufficient_data(
                "unexpected_shutdowns",
                "the unexpected-shutdown trend",
                period=period,
                have={"complete_weeks_with_use": len(weeks)},
                need={"complete_weeks_with_use": needed},
            )
        )
        return findings

    per_week = {w: sum(1 for e in found if week_start(e.day) == w) for w in weeks}
    recent, baseline = weeks[-recent_weeks:], weeks[:-recent_weeks]
    recent_total = sum(per_week[w] for w in recent)
    baseline_total = sum(per_week[w] for w in baseline)
    total = recent_total + baseline_total
    # Rates as events per 10 weeks keep the numbers whole and comparable.
    recent_rate = round(10 * recent_total / len(recent), 1)
    baseline_rate = round(10 * baseline_total / len(baseline), 1)
    if total < min_events_for_trend:
        trend = None
    elif recent_rate >= 2 * baseline_rate and recent_total > 0:
        trend = "up"
    elif recent_rate <= baseline_rate / 2:
        trend = "down"
    else:
        trend = "flat"

    by_month: dict[str, int] = defaultdict(int)
    for event in found:
        by_month[month_key(event.day)] += 1
    if trend is None:
        trend_text = f"too few ({total}) to call a trend (need {min_events_for_trend})"
    else:
        trend_text = {
            "up": "more often recently",
            "down": "less often recently",
            "flat": "about as often as before",
        }[trend]
    summary = (
        f"{total} unexpected shutdowns in {len(weeks)} complete weeks with use: "
        f"{recent_total} in the last {len(recent)} weeks, {baseline_total} in the "
        f"{len(baseline)} before; {trend_text}."
    )
    findings.append(
        make_finding(
            "unexpected_shutdowns",
            {"as_of_week": week_key(weeks[-1])},
            period=Period(weeks[0], weeks[-1] + timedelta(days=6)),
            currency=None,
            numbers={
                "total": total,
                "recent_total": recent_total,
                "baseline_total": baseline_total,
                "recent_weeks": len(recent),
                "baseline_weeks": len(baseline),
                "recent_per_10_weeks": recent_rate,
                "baseline_per_10_weeks": baseline_rate,
                "trend": trend,
                "by_week": {week_key(w): per_week[w] for w in weeks},
                "by_month": dict(sorted(by_month.items())),
            },
            summary=summary,
            evidence=(e.event_id for e in found),
            assumptions=(REPORTED_AT_BOOT, "Weeks with no use at all are left out."),
        )
    )
    return findings


def _clusters(found: list[SysEvent], cluster_days: int, cluster_min: int) -> list[Finding]:
    groups: list[list[SysEvent]] = []
    for event in found:
        if groups and (event.day - groups[-1][0].day).days < cluster_days:
            groups[-1].append(event)
        else:
            groups.append([event])

    findings = []
    for group in groups:
        if len(group) < cluster_min:
            continue
        first, last = group[0], group[-1]
        dates = ", ".join(e.day.isoformat() for e in group)
        findings.append(
            make_finding(
                "shutdown_cluster",
                {"first": first.ref},
                period=Period(first.day, last.day),
                currency=None,
                numbers={
                    "count": len(group),
                    "first_day": first.day.isoformat(),
                    "last_day": last.day.isoformat(),
                    "days": (last.day - first.day).days + 1,
                },
                summary=(
                    f"{len(group)} unexpected shutdowns within "
                    f"{(last.day - first.day).days + 1} days: {dates}."
                ),
                evidence=(e.event_id for e in group),
                assumptions=(REPORTED_AT_BOOT,),
            )
        )
    return findings

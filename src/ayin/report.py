"""Deterministic plain-text monthly report, built from stored insights. No LLM.

The same database and arguments always give byte-identical output: no clock is
read, and every list has an explicit sort order.
"""

from __future__ import annotations

import re
import sqlite3
import textwrap
from datetime import date

from ayin.analysis.money import format_minor
from ayin.analysis.periods import month_key, month_period
from ayin.analysis.timeline import minutes_text
from ayin.checkins import SOURCE as CHECKIN_SOURCE
from ayin.checkins import count_checkins
from ayin.connectors.winlog_json import SOURCE as WINLOG_SOURCE
from ayin.insights.store import Insight, latest_run, list_insights, run_sources

WIDTH = 100
MONTH_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
EVENT_TYPES = ("price_change", "missed_recurring", "anomaly")
# System insights tied to a date range; shown in the month they overlap.
SYSTEM_EVENT_TYPES = ("shutdown_cluster", "recurring_crash", "usage_gap")
SYSTEM_TREND_TYPES = ("late_night", "unexpected_shutdowns", "rhythm_drift")
SYSTEM_ANALYSES = ("late_night", "unexpected_shutdowns", "recurring_crashes", "rhythm_drift")
SOCIAL_PREFIX = "social:"
# Social findings in the order they are shown; quiet weeks are dated, the rest are trends.
SOCIAL_TREND_TYPES = (
    "social_daily_volume",
    "social_late_night",
    "social_rhythm_drift",
    "social_rewatch",
    "social_sessions",
    "social_long_session",
    "social_checking_frequency",
    "social_dm_rhythm",
    "social_network_growth",
)
SOCIAL_TYPES = (*SOCIAL_TREND_TYPES, "social_quiet_week")
REVIEW_HINT = "see `ayin insights list --status new`"


class ReportError(ValueError):
    """A user-facing problem, e.g. no analysis yet or a malformed month."""


def render_report(
    conn: sqlite3.Connection, month: str | None = None, *, by_account: bool = False
) -> str:
    """The monthly report over all accounts together; with `by_account`, followed by one
    block per account for the platforms that have two or more accounts."""
    run = latest_run(conn)
    if run is None:
        raise ReportError("No analysis found. Run `ayin analyze` first.")
    as_of = date.fromisoformat(run["as_of"])
    month = month or month_key(as_of)
    if not MONTH_PATTERN.match(month):
        raise ReportError(f"Month must look like 2026-12, got {month!r}")

    # Dismissed insights are left out everywhere; stale ones are never shown.
    insights = list_insights(conn, statuses=("new", "accepted"))
    in_month = [i for i in insights if month_key(i.period_start) == month]

    sources = run_sources(conn, run["id"])
    has_winlog = any(source["source"] == WINLOG_SOURCE for source in sources)
    # Runs saved before per-source tracking existed had bank data only.
    has_social = any(source["source"].startswith(SOCIAL_PREFIX) for source in sources)
    has_checkins = any(source["source"] == CHECKIN_SOURCE for source in sources)
    has_bank = not sources or any(
        source["source"] != WINLOG_SOURCE
        and source["source"] != CHECKIN_SOURCE
        and not source["source"].startswith(SOCIAL_PREFIX)
        for source in sources
    )
    lines = [
        f"AYIN MONTHLY REPORT  {month}",
        f"Data {run['data_start']}..{run['data_end']}, analysed as of {run['as_of']}",
    ]
    if has_winlog or has_social or has_checkins:
        lines.append("Sources:")
        lines += [
            f"  {src['source']} {src['data_start']}..{src['data_end']} "
            f"({src['event_count']} events, as of {src['as_of']})"
            for src in sources
        ]
    lines.append("")
    if has_bank:
        lines += _bank_sections(month, insights, in_month)
    if has_winlog:
        lines += _system_activity(month, insights)
    if has_social:
        lines += _social_activity(month, insights)
    if has_checkins:
        lines += _checkins(month, insights, count_checkins(conn), _checkins_in(conn, month))
    if by_account:
        lines += _accounts(conn, month)
    return "\n".join(lines).rstrip("\n") + "\n"


def _bank_sections(month: str, insights: list[Insight], in_month: list[Insight]) -> list[str]:
    lines = _summary(month, [i for i in in_month if i.type == "monthly_summary"])
    lines += _recurring([i for i in insights if i.type == "recurring"])
    for title, kind, none_text in (
        ("PRICE CHANGES", "price_change", "none"),
        ("MISSED PAYMENTS", "missed_recurring", "none"),
        ("ANOMALIES", "anomaly", "none"),
    ):
        lines += _events(f"{title} IN {month}", [i for i in in_month if i.type == kind], none_text)
    earlier = [i for i in insights if i.type in EVENT_TYPES and i.status == "new"]
    earlier = [i for i in earlier if month_key(i.period_start) != month]
    if earlier:
        lines += [
            f"  {len(earlier)} insights from other months are still new: {REVIEW_HINT}",
            "",
        ]
    lines += _projection([i for i in insights if i.type == "cashflow_projection"])
    return lines


def _tag(insight: Insight) -> str:
    return f"[{insight.short_id}{' accepted' if insight.status == 'accepted' else ''}]"


def _wrapped(text: str, indent: int = 2, bullet: str = "") -> list[str]:
    return textwrap.wrap(
        text,
        width=WIDTH,
        initial_indent=" " * indent + bullet,
        subsequent_indent=" " * (indent + len(bullet)),
    )


def _note(insight: Insight) -> list[str]:
    return _wrapped(f"note: {insight.note}", indent=4) if insight.note else []


def _summary(month: str, summaries: list[Insight]) -> list[str]:
    lines = [f"SUMMARY {month}"]
    if not summaries:
        return [*lines, "  no transactions in this month", ""]
    for insight in sorted(summaries, key=lambda i: i.currency or ""):
        n, currency = insight.numbers, insight.currency or ""
        partial = "  (partial month)" if n["partial"] else ""
        lines += [
            f"  Income    {format_minor(n['income_minor'], currency)}{partial}",
            f"  Spending  {format_minor(-n['spending_minor'], currency)}",
            f"  Net       {format_minor(n['net_minor'], currency, plus=True)}",
        ]
        # JSON storage sorts keys, so the ranking is rebuilt here.
        ranked = sorted(
            n["spending_by_category_minor"].items(), key=lambda item: (-item[1], item[0])
        )
        if ranked:
            text = ", ".join(f"{name} {format_minor(-amount, currency)}" for name, amount in ranked)
            lines += _wrapped(f"By category: {text}", bullet="")
        lines += _note(insight)
    return [*lines, ""]


def _recurring(items: list[Insight]) -> list[str]:
    lines = ["RECURRING ITEMS (current, all months)"]
    if not items:
        return [*lines, "  none detected", ""]
    for insight in sorted(items, key=lambda i: (i.currency or "", i.numbers["series"], i.type)):
        n, currency = insight.numbers, insight.currency or ""
        if n["amount_kind"] == "fixed":
            amount = format_minor(n["typical_amount_minor"], currency, plus=True)
        else:
            amount = (
                f"~{format_minor(n['typical_amount_minor'], currency, plus=True)} "
                f"({format_minor(n['max_amount_minor'], currency)} to "
                f"{format_minor(n['min_amount_minor'], currency)})"
            )
        lines += _wrapped(
            f"{n['series']}  {n['cadence']}  {amount}  last {insight.period_end}  {_tag(insight)}"
        )
        lines += _note(insight)
    return [*lines, ""]


def _events(title: str, items: list[Insight], none_text: str) -> list[str]:
    lines = [title]
    if not items:
        return [*lines, f"  {none_text}", ""]
    for insight in sorted(items, key=lambda i: (i.period_start, i.currency or "", i.fingerprint)):
        lines += _wrapped(f"{insight.summary} {_tag(insight)}")
        lines += _note(insight)
    return [*lines, ""]


def _projection(items: list[Insight]) -> list[str]:
    if not items:
        return ["PROJECTION", "  none (not enough data)", ""]
    lines: list[str] = []
    for insight in sorted(items, key=lambda i: i.currency or ""):
        n, currency = insight.numbers, insight.currency or ""
        months = n["months"]

        def fmt(amount: int, currency: str = currency) -> str:
            return format_minor(amount, currency, plus=True)

        lines.append(
            f"PROJECTION {months[0]['month']}..{months[-1]['month']} ({currency}), "
            f"as of {n['as_of']}  {_tag(insight)}"
        )
        for row in months:
            lines += [
                f"  {row['month']}  income {fmt(row['known_income_minor'])}"
                f"  spending {fmt(row['known_spending_minor'])}"
                f"  transfers {fmt(row['known_transfers_minor'])}",
                f"           variable {fmt(row['variable_low_minor'])} / "
                f"{fmt(row['variable_expected_minor'])} / {fmt(row['variable_high_minor'])}"
                f"  (low / expected / high)",
                f"           net      {fmt(row['low_minor'])} / {fmt(row['expected_minor'])} / "
                f"{fmt(row['high_minor'])}",
            ]
        lines.append(
            f"  Total  low {fmt(n['total_low_minor'])}  expected {fmt(n['total_expected_minor'])}"
            f"  high {fmt(n['total_high_minor'])}"
        )
        lines.append("  Assumptions:")
        for assumption in insight.assumptions:
            lines += _wrapped(assumption, indent=4, bullet="- ")
        lines += _note(insight)
        lines.append("")
    return lines


def _overlaps(insight: Insight, month: str) -> bool:
    period = month_period(month)
    return insight.period_start <= period.end and insight.period_end >= period.start


def _system_activity(month: str, insights: list[Insight]) -> list[str]:
    """Windows event-log section: the month's use, then trends as of the analysis date."""
    lines = [f"SYSTEM ACTIVITY IN {month}"]
    usage = [i for i in insights if i.type == "system_usage" and i.numbers["month"] == month]
    if usage:
        (insight,) = usage
        n = insight.numbers
        partial = " (partial month)" if n["partial"] else ""
        lines += _wrapped(
            f"Computer on {n['days_with_use']} of {n['days_in_month']} days{partial}, "
            f"{minutes_text(n['on_minutes'])} in total, median "
            f"{minutes_text(n['median_minutes_per_day_used'])} on days used; "
            f"{n['sessions']} sessions"
            + (f", {n['estimated_sessions']} with an estimated end" if n["estimated_sessions"]
               else "")
            + f". {_tag(insight)}"
        )
    else:
        lines.append("  no Windows events in this month")

    by_type = {kind: [i for i in insights if i.type == kind] for kind in SYSTEM_TREND_TYPES}
    for insight in by_type["late_night"]:
        nights = insight.numbers["late_nights_by_month"].get(month, 0)
        lines += _wrapped(
            f"Late nights ({insight.numbers['window']}) in {month}: {nights}. "
            f"{insight.summary} {_tag(insight)}"
        )
    for insight in by_type["unexpected_shutdowns"]:
        count = insight.numbers["by_month"].get(month, 0)
        lines += _wrapped(
            f"Unexpected shutdowns in {month}: {count}. {insight.summary} {_tag(insight)}"
        )
    dated = sorted(
        (i for i in insights if i.type in SYSTEM_EVENT_TYPES and _overlaps(i, month)),
        key=lambda i: (i.period_start, i.type, i.fingerprint),
    )
    for insight in dated:
        lines += _wrapped(f"{insight.summary} {_tag(insight)}")
    for insight in by_type["rhythm_drift"]:
        lines += _wrapped(f"{insight.summary} {_tag(insight)}")
    for insight in sorted(
        (i for i in insights if i.type == "insufficient_data"
         and i.numbers["analysis"] in SYSTEM_ANALYSES),
        key=lambda i: i.numbers["analysis"],
    ):
        lines += _wrapped(f"{insight.summary} {_tag(insight)}")
    for insight in [*by_type["late_night"], *by_type["unexpected_shutdowns"], *dated]:
        lines += _note(insight)

    earlier = [
        i for i in insights
        if i.type in SYSTEM_EVENT_TYPES and i.status == "new" and not _overlaps(i, month)
    ]
    if earlier:
        lines.append(f"  {len(earlier)} system insights from other months are still new: "
                     f"{REVIEW_HINT}")
    lines.append("  (\"On\" means the computer was running, not that someone was using it.)")
    return [*lines, ""]


def _is_social_analysis(insight: Insight) -> bool:
    return insight.type == "insufficient_data" and insight.numbers["analysis"].startswith("social_")


def _social_activity(month: str, insights: list[Insight]) -> list[str]:
    """Social-export section: low-volume weeks of the month, then trends as of the analysis date.

    Everything here counts records logged; none of it is time watched.
    """
    lines = [f"SOCIAL ACTIVITY IN {month}"]
    quiet = sorted(
        (i for i in insights if i.type == "social_quiet_week" and _overlaps(i, month)),
        key=lambda i: (i.period_start, i.fingerprint),
    )
    if quiet:
        for insight in quiet:
            lines += _wrapped(f"{insight.summary} {_tag(insight)}")
    else:
        lines.append("  no low-volume week in this month")
    rank = {kind: n for n, kind in enumerate(SOCIAL_TREND_TYPES)}
    trends = sorted(
        (i for i in insights if i.type in rank),
        key=lambda i: (rank[i.type], i.numbers.get("stream", ""), i.fingerprint),
    )
    for insight in trends:
        lines += _wrapped(f"{insight.summary} {_tag(insight)}")
    for insight in sorted(
        (i for i in insights if _is_social_analysis(i)), key=lambda i: i.numbers["analysis"]
    ):
        lines += _wrapped(f"{insight.summary} {_tag(insight)}")
    for insight in [*quiet, *trends]:
        lines += _note(insight)
    earlier = [
        i for i in insights
        if i.type == "social_quiet_week" and i.status == "new" and not _overlaps(i, month)
    ]
    if earlier:
        lines.append(
            f"  {len(earlier)} low-volume week{'s' if len(earlier) > 1 else ''} from other months "
            f"{'are' if len(earlier) > 1 else 'is'} still new: {REVIEW_HINT}"
        )
    lines.append("  (Counts of records logged in the export; no durations, not time watched.)")
    return [*lines, ""]


def _checkins_in(conn: sqlite3.Connection, month: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM checkins WHERE substr(date, 1, 7) = ?", (month,)
    ).fetchone()[0]


def _checkins(month: str, insights: list[Insight], total: int, in_month: int) -> list[str]:
    """Check-in section: how many, and the associations that passed. Never the scores."""
    lines = ["CHECK-INS", f"  {total} check-ins on file, {in_month} of them in {month}."]
    summary = [i for i in insights if i.type == "checkin_summary"]
    found = sorted(
        (i for i in insights if i.type == "checkin_association"),
        key=lambda i: (i.numbers["outcome"], i.numbers["lag_days"], i.numbers["feature"]),
    )
    waiting = [
        i
        for i in insights
        if i.type == "insufficient_data" and i.numbers["analysis"] == "checkin_associations"
    ]
    for insight in [*summary, *found, *waiting]:
        lines += _wrapped(f"{insight.summary} {_tag(insight)}")
    for insight in [*summary, *found]:
        lines += _note(insight)
    lines += _wrapped(
        "(Associations between daily social features and check-ins, not causes. "
        "Mood and energy values are not shown.)"
    )
    return [*lines, ""]


BANK_TYPES = (
    "monthly_summary", "recurring", "price_change", "missed_recurring", "anomaly",
    "cashflow_projection",
)
SYSTEM_TYPES = ("system_usage", *SYSTEM_TREND_TYPES, *SYSTEM_EVENT_TYPES, "recurring_crash")


def _accounts(conn: sqlite3.Connection, month: str) -> list[str]:
    """One block per account that has its own findings: the same sections over its data alone.

    Only platforms with two or more accounts have such findings. Labels only, no identities.
    """
    per_account = list_insights(conn, statuses=("new", "accepted"), view="accounts")
    labels = sorted({i.account for i in per_account})
    lines = []
    if not labels:
        return ["BY ACCOUNT", "  no platform has two or more accounts with data", ""]
    for label in labels:
        mine = [i for i in per_account if i.account == label]
        lines += [
            f"ACCOUNT {label}",
            "  (this account alone; the sections above cover all accounts together)",
            "",
        ]
        if any(i.type in BANK_TYPES for i in mine):
            in_month = [i for i in mine if month_key(i.period_start) == month]
            lines += _bank_sections(month, mine, in_month)
        if any(i.type in SYSTEM_TYPES or _is_system_analysis(i) for i in mine):
            lines += _system_activity(month, mine)
        if any(i.type in SOCIAL_TYPES or _is_social_analysis(i) for i in mine):
            lines += _social_activity(month, mine)
    return lines


def _is_system_analysis(insight: Insight) -> bool:
    return insight.type == "insufficient_data" and insight.numbers["analysis"] in SYSTEM_ANALYSES

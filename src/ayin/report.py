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
from ayin.analysis.periods import month_key
from ayin.insights.store import Insight, latest_run, list_insights

WIDTH = 100
MONTH_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
EVENT_TYPES = ("price_change", "missed_recurring", "anomaly")
REVIEW_HINT = "see `ayin insights list --status new`"


class ReportError(ValueError):
    """A user-facing problem, e.g. no analysis yet or a malformed month."""


def render_report(conn: sqlite3.Connection, month: str | None = None) -> str:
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

    lines = [
        f"AYIN MONTHLY REPORT  {month}",
        f"Data {run['data_start']}..{run['data_end']}, analysed as of {run['as_of']}",
        "",
    ]
    lines += _summary(month, [i for i in in_month if i.type == "monthly_summary"])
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
    return "\n".join(lines).rstrip("\n") + "\n"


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

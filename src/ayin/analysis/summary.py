"""Monthly income, spending by category and net, per currency."""

from __future__ import annotations

from collections import defaultdict

from ayin.analysis.data import Txn, data_coverage, is_income, is_transfer
from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.money import format_minor
from ayin.analysis.periods import Period, complete_months, month_period

TOP_CATEGORIES_IN_SUMMARY = 3


def monthly_summary(txns: list[Txn], *, coverage: Period | None = None) -> list[Finding]:
    """One finding per (local month, currency). Transfers are excluded."""
    if not txns:
        return []
    complete = set(complete_months(coverage or data_coverage(txns)))

    groups: dict[tuple[str, str], list[Txn]] = defaultdict(list)
    for txn in txns:
        if not is_transfer(txn):
            groups[(txn.month, txn.currency)].append(txn)

    findings = []
    for (month, currency), items in sorted(groups.items()):
        income = 0
        by_category: dict[str, int] = defaultdict(int)
        for txn in items:
            if is_income(txn):
                income += txn.amount_minor
            else:
                by_category[txn.category] -= txn.amount_minor
        spending = sum(by_category.values())
        net = income - spending
        partial = month not in complete

        ranked = sorted(by_category.items(), key=lambda item: (-item[1], item[0]))
        largest = ", ".join(
            f"{category} {format_minor(amount, currency)}"
            for category, amount in ranked[:TOP_CATEGORIES_IN_SUMMARY]
        )
        summary = (
            f"{month}{' (partial month)' if partial else ''}: "
            f"income {format_minor(income, currency)}, "
            f"spending {format_minor(spending, currency)}, "
            f"net {format_minor(net, currency, plus=True)}."
            + (f" Largest spending: {largest}." if largest else "")
        )
        findings.append(
            make_finding(
                "monthly_summary",
                {"month": month, "currency": currency},
                period=month_period(month),
                currency=currency,
                numbers={
                    "month": month,
                    "income_minor": income,
                    "spending_minor": spending,
                    "net_minor": net,
                    "spending_by_category_minor": dict(ranked),
                    "transaction_count": len(items),
                    "partial": partial,
                },
                summary=summary,
                evidence=(txn.event_id for txn in items),
            )
        )
    return findings

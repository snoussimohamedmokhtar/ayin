"""Unusually large spending (median/MAD), per transaction and per category-month."""

from __future__ import annotations

import statistics
from collections import defaultdict

from ayin.analysis.data import Txn, data_coverage, is_income, is_transfer
from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.money import format_minor
from ayin.analysis.periods import Period, complete_months, month_period
from ayin.analysis.recurring import find_series
from ayin.analysis.stats import mad, median_minor, modified_z


def detect_anomalies(
    txns: list[Txn],
    *,
    coverage: Period | None = None,
    z_threshold: float = 3.5,
    min_ratio: float = 2.0,
    min_category_history: int = 8,
    min_month_history: int = 6,
) -> list[Finding]:
    """High-side spending anomalies only; transfers and income are ignored.

    Fixed-amount recurring payments are excluded: their changes are reported
    as price_change, and their zero spread would make any change look extreme.
    Transactions already flagged are left out of the category-month totals,
    so one large purchase isn't reported twice.
    """
    if not txns:
        return []
    recurring_ids = {t.event_id for s in find_series(txns) if s.fixed for t in s.txns}
    candidates = [
        t
        for t in txns
        if not is_transfer(t) and not is_income(t) and t.event_id not in recurring_ids
    ]
    months = complete_months(coverage or data_coverage(txns))

    findings: list[Finding] = []
    for currency in sorted({t.currency for t in candidates}):
        in_currency = [t for t in candidates if t.currency == currency]
        txn_findings = _transaction_anomalies(
            in_currency, currency, z_threshold, min_ratio, min_category_history
        )
        flagged = {event_id for f in txn_findings for event_id in f.evidence}
        findings.extend(txn_findings)
        findings.extend(
            _category_month_anomalies(
                [t for t in in_currency if t.event_id not in flagged],
                currency,
                months,
                z_threshold,
                min_ratio,
                min_month_history,
            )
        )
    return findings


def _transaction_anomalies(
    txns: list[Txn],
    currency: str,
    z_threshold: float,
    min_ratio: float,
    min_category_history: int,
) -> list[Finding]:
    spending = [t for t in txns if t.amount_minor < 0]
    by_category: dict[str, list[Txn]] = defaultdict(list)
    for txn in spending:
        by_category[txn.category].append(txn)

    findings = []
    for txn in sorted(spending, key=lambda t: (t.day, t.event_id)):
        own_history = by_category[txn.category]
        if len(own_history) >= min_category_history:
            pool, baseline = own_history, txn.category
        else:
            pool, baseline = spending, "all_spending"
        magnitudes = [-t.amount_minor for t in pool]
        center = statistics.median(magnitudes)
        value = -txn.amount_minor
        z = modified_z(value, center, mad(magnitudes))
        if z is None or z < z_threshold or value < min_ratio * center:
            continue

        typical = median_minor(magnitudes)
        ratio = round(value / center, 1)
        compared_to = "spending" if baseline == "all_spending" else f"{baseline} spending"
        findings.append(
            make_finding(
                "anomaly",
                {"level": "transaction", "ref": txn.ref},
                period=Period(txn.day, txn.day),
                currency=currency,
                numbers={
                    "level": "transaction",
                    "text": txn.text,
                    "category": txn.category,
                    "amount_minor": txn.amount_minor,
                    "baseline": baseline,
                    "baseline_median_minor": typical,
                    "baseline_size": len(pool),
                    "z_score": round(z, 1),
                    "ratio_to_median": ratio,
                },
                summary=(
                    f"{txn.text} {format_minor(txn.amount_minor, currency)} on "
                    f"{txn.day.isoformat()} is unusually large: {ratio}x the median "
                    f"{compared_to} payment ({format_minor(typical, currency)})."
                ),
                evidence=[txn.event_id],
            )
        )
    return findings


def _category_month_anomalies(
    txns: list[Txn],
    currency: str,
    months: list[str],
    z_threshold: float,
    min_ratio: float,
    min_month_history: int,
) -> list[Finding]:
    complete = set(months)
    totals: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    members: dict[tuple[str, str], list[int]] = defaultdict(list)
    for txn in txns:
        if txn.month in complete:
            totals[txn.category][txn.month] -= txn.amount_minor  # refunds net out
            members[(txn.category, txn.month)].append(txn.event_id)

    findings = []
    for category in sorted(totals):
        if sum(1 for m in months if totals[category].get(m, 0) > 0) < min_month_history:
            continue
        values = [totals[category].get(m, 0) for m in months]
        center = statistics.median(values)
        spread = mad(values)
        for month, value in zip(months, values, strict=True):
            z = modified_z(value, center, spread)
            if z is None or z < z_threshold or value < min_ratio * center:
                continue
            typical = median_minor(values)
            findings.append(
                make_finding(
                    "anomaly",
                    {
                        "level": "category_month",
                        "category": category,
                        "month": month,
                        "currency": currency,
                    },
                    period=month_period(month),
                    currency=currency,
                    numbers={
                        "level": "category_month",
                        "category": category,
                        "month": month,
                        "total_minor": value,
                        "baseline_median_minor": typical,
                        "baseline_months": len(months),
                        "z_score": round(z, 1),
                        "ratio_to_median": round(value / center, 1),
                    },
                    summary=(
                        f"{category} spending in {month} was {format_minor(value, currency)}, "
                        f"{round(value / center, 1)}x the usual month "
                        f"({format_minor(typical, currency)})."
                    ),
                    evidence=members[(category, month)],
                )
            )
    return findings

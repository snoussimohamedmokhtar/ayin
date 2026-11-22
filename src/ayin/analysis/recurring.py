"""Recurring series (salary, rent, subscriptions, habits), price changes, missed payments."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import pairwise

from ayin.analysis.data import Txn
from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.money import format_minor
from ayin.analysis.periods import Period, add_months, month_key
from ayin.analysis.stats import median_minor
from ayin.merchants.normalize import normalize_text


@dataclass(frozen=True)
class Cadence:
    name: str
    nominal_days: int
    min_days: int
    max_days: int

    def fits(self, gap_days: int, periods: int = 1) -> bool:
        return periods * self.min_days <= gap_days <= periods * self.max_days

    def nth_after(self, day: date, n: int) -> date:
        # Computed from `day` each time (not chained) so month-end clamping
        # doesn't drift: Jan 31 -> Feb 28 -> Mar 31.
        if self.name == "monthly":
            return add_months(day, n)
        return day + timedelta(days=self.nominal_days * n)

    def next_after(self, day: date) -> date:
        return self.nth_after(day, 1)

    @property
    def grace_days(self) -> int:
        return self.max_days - self.nominal_days


WEEKLY = Cadence("weekly", 7, 6, 8)
MONTHLY = Cadence("monthly", 30, 26, 35)
CADENCES = (WEEKLY, MONTHLY)


@dataclass(frozen=True)
class Series:
    key: str  # entity name, or 'text:<normalized description>' when unlinked
    label: str
    currency: str
    category: str
    cadence: Cadence
    txns: tuple[Txn, ...]  # chronological
    fixed: bool  # (piecewise) constant amount: salary, rent, subscriptions
    typical_minor: int


def find_series(
    txns: list[Txn],
    *,
    min_occurrences: int = 3,
    min_regularity: float = 0.8,
    min_fixed_ratio: float = 0.7,
) -> list[Series]:
    groups: dict[tuple[str, str], list[Txn]] = defaultdict(list)
    for txn in txns:
        groups[(txn.currency, _series_key(txn)[0])].append(txn)

    series = []
    for (currency, key), items in sorted(groups.items()):
        if len(items) < min_occurrences:
            continue
        items.sort(key=lambda t: (t.day, t.event_id))
        gaps = [(b.day - a.day).days for a, b in pairwise(items)]
        cadence = _match_cadence(gaps, min_regularity)
        if cadence is None:
            continue
        amounts = [t.amount_minor for t in items]
        equal_pairs = sum(a == b for a, b in pairwise(amounts))
        fixed = equal_pairs / len(gaps) >= min_fixed_ratio
        series.append(
            Series(
                key=key,
                label=_series_key(items[-1])[1],
                currency=currency,
                category=items[-1].category,
                cadence=cadence,
                txns=tuple(items),
                fixed=fixed,
                typical_minor=median_minor(amounts[-3:] if fixed else amounts),
            )
        )
    return series


def detect_recurring(
    txns: list[Txn],
    *,
    as_of: date,
    min_occurrences: int = 3,
    min_regularity: float = 0.8,
    min_fixed_ratio: float = 0.7,
) -> list[Finding]:
    """Recurring series, plus price changes and missed payments for fixed-amount ones.

    Missed payments are only reported for fixed-amount series: variable habits
    skip occurrences naturally, so their gaps aren't news.
    """
    findings = []
    for series in find_series(
        txns,
        min_occurrences=min_occurrences,
        min_regularity=min_regularity,
        min_fixed_ratio=min_fixed_ratio,
    ):
        findings.append(_recurring_finding(series))
        if series.fixed:
            findings.extend(_price_change_findings(series))
            findings.extend(_missed_findings(series, as_of))
    return findings


def _series_key(txn: Txn) -> tuple[str, str]:
    if txn.entity:
        return txn.entity, txn.entity
    normalized = normalize_text(txn.text)
    return f"text:{normalized}", normalized


def _match_cadence(gaps: list[int], min_regularity: float) -> Cadence | None:
    # A gap of two periods counts as regular (one missed occurrence), but most
    # gaps must be single periods so e.g. a biweekly series isn't called weekly.
    for cadence in CADENCES:
        single = sum(cadence.fits(gap) for gap in gaps)
        double = sum(cadence.fits(gap, periods=2) for gap in gaps)
        if single >= len(gaps) / 2 and (single + double) / len(gaps) >= min_regularity:
            return cadence
    return None


def _recurring_finding(series: Series) -> Finding:
    amounts = [t.amount_minor for t in series.txns]
    first, last = series.txns[0].day, series.txns[-1].day
    currency = series.currency
    direction = "income" if series.typical_minor > 0 else "payment"
    if series.fixed:
        amount_text = f"currently {format_minor(series.typical_minor, currency)}"
    else:
        amount_text = (
            f"typically {format_minor(series.typical_minor, currency)} "
            f"(between {format_minor(max(amounts), currency)} "
            f"and {format_minor(min(amounts), currency)})"
        )
    return make_finding(
        "recurring",
        {"series": series.key, "currency": currency, "cadence": series.cadence.name},
        period=Period(first, last),
        currency=currency,
        numbers={
            "series": series.label,
            "category": series.category,
            "cadence": series.cadence.name,
            "occurrences": len(series.txns),
            "amount_kind": "fixed" if series.fixed else "variable",
            "typical_amount_minor": series.typical_minor,
            "min_amount_minor": min(amounts),
            "max_amount_minor": max(amounts),
        },
        summary=(
            f"{series.label}: {series.cadence.name} {direction}, {len(series.txns)} times "
            f"from {first.isoformat()} to {last.isoformat()}, {amount_text}."
        ),
        evidence=(t.event_id for t in series.txns),
    )


def _price_change_findings(series: Series) -> list[Finding]:
    runs: list[list[Txn]] = []
    for txn in series.txns:
        if runs and runs[-1][0].amount_minor == txn.amount_minor:
            runs[-1].append(txn)
        else:
            runs.append([txn])

    # A change counts only once the new amount has held for 2+ occurrences.
    findings = []
    stable = runs[0]
    for run in runs[1:]:
        if len(run) < 2:
            continue
        old, new = stable[0].amount_minor, run[0].amount_minor
        if new != old:
            change_pct = round((abs(new) - abs(old)) / abs(old) * 100, 1)
            effective = run[0].day
            findings.append(
                make_finding(
                    "price_change",
                    {"series": series.key, "currency": series.currency, "first_new": run[0].ref},
                    period=Period(effective, effective),
                    currency=series.currency,
                    numbers={
                        "series": series.label,
                        "old_amount_minor": old,
                        "new_amount_minor": new,
                        "change_minor": new - old,
                        "change_pct": change_pct,
                        "effective": effective.isoformat(),
                    },
                    summary=(
                        f"{series.label} changed from {format_minor(old, series.currency)} "
                        f"to {format_minor(new, series.currency)} ({change_pct:+.1f}%) "
                        f"on {effective.isoformat()}."
                    ),
                    evidence=[stable[-1].event_id, *(t.event_id for t in run)],
                )
            )
        stable = run
    return findings


def _missed_findings(series: Series, as_of: date) -> list[Finding]:
    cadence = series.cadence
    missed: list[tuple[date, list[Txn]]] = [
        (cadence.next_after(a.day), [a, b])
        for a, b in pairwise(series.txns)
        if cadence.fits((b.day - a.day).days, periods=2)
    ]
    # Overdue after the last occurrence: report only the first, since a series
    # that stopped would otherwise produce one finding per period forever.
    last = series.txns[-1]
    overdue = cadence.next_after(last.day)
    if overdue + timedelta(days=cadence.grace_days) < as_of:
        missed.append((overdue, [last]))

    findings = []
    for expected, neighbours in missed:
        when = month_key(expected) if cadence is MONTHLY else expected.isoformat()
        findings.append(
            make_finding(
                "missed_recurring",
                {"series": series.key, "currency": series.currency, "expected": when},
                period=Period(expected, expected),
                currency=series.currency,
                numbers={
                    "series": series.label,
                    "cadence": cadence.name,
                    "expected": expected.isoformat(),
                    "expected_amount_minor": series.typical_minor,
                },
                summary=(
                    f"{series.label}: the {cadence.name} "
                    f"{format_minor(series.typical_minor, series.currency)} expected around "
                    f"{expected.isoformat()} did not appear."
                ),
                evidence=(t.event_id for t in neighbours),
            )
        )
    return findings

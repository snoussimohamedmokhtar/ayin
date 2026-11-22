"""Cash-flow projection: a low/expected/high range with its assumptions listed."""

from __future__ import annotations

from datetime import date

from ayin.analysis.anomalies import detect_anomalies
from ayin.analysis.data import TRANSFER_CATEGORY, Txn, data_coverage, is_transfer
from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.money import format_minor
from ayin.analysis.periods import Period, add_months, complete_months, month_key, month_period
from ayin.analysis.recurring import Series, find_series
from ayin.analysis.stats import median_minor

ACTIVE_WITHIN_PERIODS = 2


def project_cashflow(
    txns: list[Txn],
    *,
    as_of: date,
    horizon_months: int = 3,
    baseline_months: int = 6,
) -> list[Finding]:
    """One projection per currency for the `horizon_months` after as_of's month.

    Known part: active fixed-amount recurring series at their current amount,
    with recurring transfers reported separately from spending. Variable part:
    the net of everything else over the last `baseline_months` complete months
    (transfers and one-off anomalies excluded); worst / median / best month.
    """
    txns = [t for t in txns if t.day <= as_of]
    if not txns:
        return []
    fixed_series = [s for s in find_series(txns) if s.fixed]
    recurring_ids = {t.event_id for s in fixed_series for t in s.txns}
    anomalies = [
        f for f in detect_anomalies(txns) if f.numbers["level"] == "transaction"
    ]
    baseline = complete_months(data_coverage(txns))[-baseline_months:]
    first_month = date(as_of.year, as_of.month, 1)
    horizon = [month_key(add_months(first_month, i)) for i in range(1, horizon_months + 1)]

    return [
        _project_currency(
            currency,
            [t for t in txns if t.currency == currency],
            [s for s in fixed_series if s.currency == currency and _is_active(s, as_of)],
            recurring_ids,
            [f for f in anomalies if f.currency == currency],
            baseline,
            baseline_months,
            horizon,
            as_of,
        )
        for currency in sorted({t.currency for t in txns})
    ]


def _is_active(series: Series, as_of: date) -> bool:
    max_gap = ACTIVE_WITHIN_PERIODS * series.cadence.max_days
    return (as_of - series.txns[-1].day).days <= max_gap


def _project_currency(
    currency: str,
    txns: list[Txn],
    active: list[Series],
    recurring_ids: set[int],
    anomalies: list[Finding],
    baseline: list[str],
    wanted_baseline: int,
    horizon: list[str],
    as_of: date,
) -> Finding:
    excluded = [f for f in anomalies if month_key(f.period.start) in baseline]
    excluded_ids = {event_id for f in excluded for event_id in f.evidence}

    variable = {month: 0 for month in baseline}
    for txn in txns:
        if (
            txn.month in variable
            and not is_transfer(txn)
            and txn.event_id not in recurring_ids
            and txn.event_id not in excluded_ids
        ):
            variable[txn.month] += txn.amount_minor
    values = list(variable.values())
    low, expected, high = (min(values), median_minor(values), max(values)) if values else (0, 0, 0)

    known = {month: {"income": 0, "spending": 0, "transfers": 0} for month in horizon}
    for series in active:
        n = 1
        while (key := month_key(series.cadence.nth_after(series.txns[-1].day, n))) <= horizon[-1]:
            if key in known:
                if series.category == TRANSFER_CATEGORY:
                    bucket = "transfers"
                elif series.typical_minor > 0:
                    bucket = "income"
                else:
                    bucket = "spending"
                known[key][bucket] += series.typical_minor
            n += 1

    rows = []
    for month in horizon:
        known_net = sum(known[month].values())
        rows.append(
            {
                "month": month,
                "known_income_minor": known[month]["income"],
                "known_spending_minor": -known[month]["spending"],
                "known_transfers_minor": -known[month]["transfers"],
                "variable_low_minor": low,
                "variable_expected_minor": expected,
                "variable_high_minor": high,
                "low_minor": known_net + low,
                "expected_minor": known_net + expected,
                "high_minor": known_net + high,
            }
        )
    totals = {
        f"total_{level}_minor": sum(row[f"{level}_minor"] for row in rows)
        for level in ("low", "expected", "high")
    }

    def fmt(amount: int) -> str:
        return format_minor(amount, currency, plus=True)

    period = Period(month_period(horizon[0]).start, month_period(horizon[-1]).end)
    return make_finding(
        "cashflow_projection",
        {"currency": currency, "as_of_month": month_key(as_of), "horizon_months": len(horizon)},
        period=period,
        currency=currency,
        numbers={
            "as_of": as_of.isoformat(),
            "baseline_months": baseline,
            "months": rows,
            **totals,
        },
        summary=(
            f"Projected net cash flow for {horizon[0]}..{horizon[-1]}: between "
            f"{fmt(totals['total_low_minor'])} and {fmt(totals['total_high_minor'])}, "
            f"most likely {fmt(totals['total_expected_minor'])}."
        ),
        evidence=[*(s.txns[-1].event_id for s in active), *excluded_ids],
        assumptions=_assumptions(
            currency, active, excluded, baseline, wanted_baseline, (low, expected, high), as_of
        ),
    )


def _assumptions(
    currency: str,
    active: list[Series],
    excluded: list[Finding],
    baseline: list[str],
    wanted_baseline: int,
    variable: tuple[int, int, int],
    as_of: date,
) -> list[str]:
    def item(series: Series) -> str:
        amount = format_minor(series.typical_minor, currency, plus=True)
        return f"{series.label} {amount} {series.cadence.name}"

    transfers = [s for s in active if s.category == TRANSFER_CATEGORY]
    others = [s for s in active if s.category != TRANSFER_CATEGORY]
    low, expected, high = variable

    assumptions = [
        "This is net cash flow (money in minus money out), not an account balance: "
        "the bank exports give no starting balance.",
        "Known recurring items continue at their current amounts: "
        + ("; ".join(item(s) for s in others) if others else "none detected")
        + ".",
    ]
    if transfers:
        assumptions.append(
            "Recurring transfers are counted as cash out, separately from spending: "
            + "; ".join(item(s) for s in transfers)
            + "."
        )
    if baseline:
        assumptions.append(
            f"The variable part (everything else, refunds netted, transfers excluded) comes "
            f"from the {len(baseline)} complete months {baseline[0]}..{baseline[-1]}: "
            f"worst month {format_minor(low, currency, plus=True)}, median "
            f"{format_minor(expected, currency, plus=True)}, best "
            f"{format_minor(high, currency, plus=True)}."
        )
        if len(baseline) < wanted_baseline:
            assumptions.append(
                f"Only {len(baseline)} complete months were available "
                f"(wanted {wanted_baseline}), so the range is less reliable."
            )
    else:
        assumptions.append("No complete month is available, so the variable part is 0.")
    if excluded:
        assumptions.append(
            "One-off anomalies are excluded from the variable part: "
            + "; ".join(
                f"{f.numbers['text']} {format_minor(f.numbers['amount_minor'], currency)} "
                f"on {f.period.start.isoformat()}"
                for f in excluded
            )
            + "."
        )
    assumptions.append(
        "A missed or late recurring payment (such as a salary) is not modelled. Items count "
        f"as active if paid within the last {ACTIVE_WITHIN_PERIODS} periods before "
        f"{as_of.isoformat()}."
    )
    if as_of != month_period(month_key(as_of)).end:
        assumptions.append(
            f"The rest of {month_key(as_of)} after {as_of.isoformat()} is not projected."
        )
    return assumptions

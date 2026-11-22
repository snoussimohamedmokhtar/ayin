from datetime import date

from factories import assert_money_is_int, txn

from ayin.analysis.cashflow import project_cashflow
from ayin.analysis.stats import median_minor
from ayin.generators import fake_bank_year as year

AS_OF = date(2026, 12, 31)
FIXED_SERIES = {"Employer", "Landlord", "Savings Account", "StreamFlix"}


def _project(txns, **kwargs):
    (finding,) = project_cashflow(txns, as_of=kwargs.pop("as_of", AS_OF), **kwargs)
    return finding


def test_projects_the_next_three_months_as_a_range(year_txns):
    finding = _project(year_txns)

    assert [row["month"] for row in finding.numbers["months"]] == ["2027-01", "2027-02", "2027-03"]
    for row in finding.numbers["months"]:
        assert row["low_minor"] <= row["expected_minor"] <= row["high_minor"]
    n = finding.numbers
    assert n["total_low_minor"] <= n["total_expected_minor"] <= n["total_high_minor"]
    assert_money_is_int(finding.numbers)


def test_known_items_and_transfers_are_separate(year_txns):
    for row in _project(year_txns).numbers["months"]:
        assert row["known_income_minor"] == year.SALARY[1]
        assert row["known_spending_minor"] == -(year.RENT[1] + year.SUBSCRIPTION_NEW)
        assert row["known_transfers_minor"] == -year.SAVINGS[1]


def test_variable_part_matches_an_independent_computation(year_txns):
    baseline = ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
    monthly = {month: 0 for month in baseline}
    for t in year_txns:
        if t.month in monthly and t.entity not in FIXED_SERIES and t.text != year.ONE_OFF[1]:
            monthly[t.month] += t.amount_minor

    finding = _project(year_txns)

    assert finding.numbers["baseline_months"] == baseline
    row = finding.numbers["months"][0]
    assert row["variable_low_minor"] == min(monthly.values())
    assert row["variable_expected_minor"] == median_minor(list(monthly.values()))
    assert row["variable_high_minor"] == max(monthly.values())


def test_assumptions_are_listed(year_txns):
    finding = _project(year_txns)
    text = " ".join(finding.assumptions)

    assert "not an account balance" in text
    assert "Employer +3,200.000 TND monthly" in text
    assert any(
        "transfers are counted as cash out" in a and "Savings Account -300.000 TND" in a
        for a in finding.assumptions
    )
    assert "2026-07..2026-12" in text
    assert f"{year.ONE_OFF[1]} -2,450.000 TND on 2026-09-18" in text
    assert "missed or late" in text
    one_off = next(t for t in year_txns if t.text == year.ONE_OFF[1])
    assert one_off.event_id in finding.evidence


def test_data_after_as_of_is_ignored(year_txns):
    mid_year = date(2026, 6, 30)
    truncated = [t for t in year_txns if t.day <= mid_year]

    with_future = _project(year_txns, as_of=mid_year)
    without_future = _project(truncated, as_of=mid_year)

    assert with_future == without_future
    assert [r["month"] for r in with_future.numbers["months"]] == ["2026-07", "2026-08", "2026-09"]


def test_is_deterministic(year_txns):
    assert _project(year_txns) == _project(year_txns)


def test_inactive_series_are_not_projected():
    gym = [txn(f"2026-0{m}-10", -50_000, entity="Gym", category="sport") for m in (1, 2, 3)]
    other = [txn("2026-12-31", -1_000, category="misc")]

    finding = _project(gym + other)

    assert all(row["known_spending_minor"] == 0 for row in finding.numbers["months"])
    assert "Gym" not in " ".join(finding.assumptions)


def test_one_projection_per_currency():
    txns = [
        txn("2026-11-01", -10_000, currency="TND", category="misc"),
        txn("2026-12-31", -5_000, currency="TND", category="misc"),
        txn("2026-12-31", -2_000, currency="EUR", category="misc"),
    ]

    findings = project_cashflow(txns, as_of=AS_OF)

    assert [f.currency for f in findings] == ["EUR", "TND"]
    assert all(f.currency in f.summary for f in findings)

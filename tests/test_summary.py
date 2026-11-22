from factories import assert_money_is_int, txn

from ayin.analysis.findings import fingerprint
from ayin.analysis.summary import monthly_summary
from ayin.generators import fake_bank_year as year


def _by_month(findings):
    return {f.numbers["month"]: f for f in findings}


def test_twelve_complete_months(year_txns):
    findings = monthly_summary(year_txns)

    assert sorted(_by_month(findings)) == [f"2026-{m:02d}" for m in range(1, 13)]
    assert not any(f.numbers["partial"] for f in findings)
    for finding in findings:
        assert_money_is_int(finding.numbers)


def test_net_matches_an_independent_sql_sum(year_db, year_txns):
    rows = year_db.execute(
        """
        SELECT substr(e.ts, 1, 7) AS month, SUM(e.amount_minor) AS net
        FROM events e
        LEFT JOIN event_entities l
               ON l.event_id = e.id AND l.role IN ('merchant', 'counterparty')
        LEFT JOIN entities en ON en.id = l.entity_id
        WHERE COALESCE(en.category, '') != 'transfer'
        GROUP BY month
        """
    ).fetchall()
    expected = {row["month"]: row["net"] for row in rows}

    actual = {m: f.numbers["net_minor"] for m, f in _by_month(monthly_summary(year_txns)).items()}

    assert actual == expected


def test_missed_salary_month_has_no_income(year_txns):
    by_month = _by_month(monthly_summary(year_txns))

    assert by_month["2026-06"].numbers["income_minor"] == 0
    assert by_month["2026-05"].numbers["income_minor"] == year.SALARY[1]


def test_transfers_are_excluded(year_txns):
    for finding in monthly_summary(year_txns):
        assert "transfer" not in finding.numbers["spending_by_category_minor"]
        assert "Virement" not in finding.summary


def test_refund_reduces_category_spending():
    findings = monthly_summary(
        [
            txn("2026-03-01", -100_000, category="groceries"),
            txn("2026-03-09", 20_000, category="groceries"),  # refund
            txn("2026-03-31", 500_000, category="income"),
        ]
    )

    (march,) = findings
    assert march.numbers["spending_by_category_minor"] == {"groceries": 80_000}
    assert march.numbers["income_minor"] == 500_000
    assert march.numbers["net_minor"] == 420_000


def test_currencies_are_never_summed_together():
    findings = monthly_summary(
        [
            txn("2026-03-01", -10_000, currency="TND", category="groceries"),
            txn("2026-03-31", -2_000, currency="EUR", category="groceries"),
        ]
    )

    totals = {f.currency: f.numbers["spending_minor"] for f in findings}
    assert totals == {"TND": 10_000, "EUR": 2_000}
    assert all(f.summary.count(f.currency) >= 3 for f in findings)


def test_partial_months_are_flagged():
    findings = monthly_summary(
        [txn("2026-01-15", -1, category="x"), txn("2026-02-28", -1, category="x")]
    )

    partial = {f.numbers["month"]: f.numbers["partial"] for f in findings}
    assert partial == {"2026-01": True, "2026-02": False}


def test_fingerprint_is_month_and_currency(year_txns):
    june = _by_month(monthly_summary(year_txns))["2026-06"]

    assert june.fingerprint == fingerprint(
        "monthly_summary", {"month": "2026-06", "currency": "TND"}
    )

from dataclasses import replace
from datetime import date, timedelta

from factories import assert_money_is_int, txn

from ayin.analysis.anomalies import detect_anomalies
from ayin.analysis.findings import fingerprint
from ayin.generators import fake_bank_year as year


def _groceries(amounts, start="2026-01-01", step_days=3, currency="TND"):
    first = date.fromisoformat(start)
    return [
        txn(first + timedelta(days=i * step_days), -amount, category="groceries", currency=currency)
        for i, amount in enumerate(amounts)
    ]


def test_only_the_planted_one_off_is_flagged(year_txns):
    findings = detect_anomalies(year_txns)

    (anomaly,) = findings  # no month-level or other false positives in normal months
    day, text, amount = year.ONE_OFF
    assert anomaly.numbers["level"] == "transaction"
    assert anomaly.numbers["amount_minor"] == amount
    assert anomaly.period.start == day
    assert text in anomaly.summary
    assert_money_is_int(anomaly.numbers)


def test_one_off_without_category_history_falls_back_to_all_spending(year_txns):
    (anomaly,) = detect_anomalies(year_txns)

    assert anomaly.numbers["category"] == "home"
    assert anomaly.numbers["baseline"] == "all_spending"


def test_fingerprint_uses_the_transaction_ref_and_survives_rebuild(year_txns):
    (anomaly,) = detect_anomalies(year_txns)
    one_off = next(t for t in year_txns if t.text == year.ONE_OFF[1])

    assert anomaly.fingerprint == fingerprint(
        "anomaly", {"level": "transaction", "ref": one_off.ref}
    )
    rebuilt = [replace(t, event_id=t.event_id + 10_000) for t in year_txns]
    assert [f.fingerprint for f in detect_anomalies(rebuilt)] == [anomaly.fingerprint]


def test_flags_against_own_category_when_history_is_enough():
    txns = _groceries([48_000, 52_000, 50_000, 47_000, 55_000, 51_000, 49_000, 53_000, 400_000])

    (anomaly,) = detect_anomalies(txns)

    assert anomaly.numbers["baseline"] == "groceries"
    assert anomaly.numbers["amount_minor"] == -400_000


def test_ratio_guard_ignores_statistically_odd_but_small_differences():
    # Very tight history, so 15.000 has a huge z-score, but it is < 2x the median.
    txns = _groceries([10_000, 10_010, 10_020, 10_000, 10_010, 10_020, 10_000, 10_010, 15_000])

    assert detect_anomalies(txns) == []


def test_category_month_anomaly_from_many_small_payments():
    txns = []
    for month in range(1, 10):
        varying = 19_500 + month * 1_000  # monthly totals must differ, or MAD is 0
        txns += _groceries([20_000, 21_000, 19_000, 20_500, varying], start=f"2026-{month:02d}-01")
    # Month 10: twenty ordinary-sized payments, so no single one stands out.
    txns += _groceries([20_000] * 20, start="2026-10-01", step_days=1)
    txns.append(txn("2026-10-31", -20_000, category="groceries"))  # covers all of October

    findings = detect_anomalies(txns)

    assert [(f.numbers["level"], f.numbers["month"]) for f in findings] == [
        ("category_month", "2026-10")
    ]
    assert_money_is_int(findings[0].numbers)


def test_currencies_are_analyzed_separately():
    # EUR payments are 10x the TND ones, but each is normal within its currency.
    amounts = [5_000, 5_200, 4_800, 5_100, 4_900, 5_300, 4_700, 5_000, 5_150]
    tnd = _groceries(amounts, currency="TND")
    eur = _groceries([a * 10 for a in amounts], currency="EUR")

    assert detect_anomalies(tnd + eur) == []


def test_fixed_recurring_payments_are_never_anomalies():
    rent = [txn(f"2026-{m:02d}-05", -900_000, entity="Landlord", category="housing")
            for m in range(1, 13)]
    small = _groceries([5_000, 6_000, 5_500, 4_500, 5_200, 6_100, 4_900, 5_800])

    assert detect_anomalies(rent + small) == []

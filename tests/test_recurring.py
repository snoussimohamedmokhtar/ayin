from dataclasses import replace
from datetime import date

from factories import assert_money_is_int, txn

from ayin.analysis.findings import fingerprint
from ayin.analysis.recurring import detect_recurring
from ayin.generators import fake_bank_year as year

AS_OF = date(2026, 12, 31)


def _of_type(findings, finding_type):
    return [f for f in findings if f.type == finding_type]


def test_detects_exactly_the_planted_and_regular_series(year_txns):
    recurring = _of_type(detect_recurring(year_txns, as_of=AS_OF), "recurring")

    assert {(f.numbers["series"], f.numbers["cadence"]) for f in recurring} == {
        ("Employer", "monthly"),
        ("Landlord", "monthly"),
        ("Savings Account", "monthly"),
        ("StreamFlix", "monthly"),
        ("Hammam El Bey", "weekly"),
    }
    for finding in recurring:
        assert_money_is_int(finding.numbers)


def test_weekly_habit_is_variable_with_its_range(year_txns):
    recurring = _of_type(detect_recurring(year_txns, as_of=AS_OF), "recurring")
    hammam = next(f for f in recurring if f.numbers["series"] == "Hammam El Bey")

    assert hammam.numbers["amount_kind"] == "variable"
    assert -20_000 <= hammam.numbers["min_amount_minor"] <= hammam.numbers["max_amount_minor"]
    assert hammam.numbers["max_amount_minor"] <= -15_000
    others = [f for f in recurring if f is not hammam]
    assert all(f.numbers["amount_kind"] == "fixed" for f in others)


def test_typical_amount_is_the_current_price(year_txns):
    recurring = {
        f.numbers["series"]: f
        for f in _of_type(detect_recurring(year_txns, as_of=AS_OF), "recurring")
    }

    assert recurring["StreamFlix"].numbers["typical_amount_minor"] == year.SUBSCRIPTION_NEW
    assert recurring["Employer"].numbers["typical_amount_minor"] == year.SALARY[1]


def test_subscription_price_increase(year_txns):
    (change,) = _of_type(detect_recurring(year_txns, as_of=AS_OF), "price_change")

    assert change.numbers["series"] == "StreamFlix"
    assert change.numbers["old_amount_minor"] == year.SUBSCRIPTION_OLD
    assert change.numbers["new_amount_minor"] == year.SUBSCRIPTION_NEW
    assert change.numbers["effective"] == year.SUBSCRIPTION_INCREASE.isoformat()
    assert change.numbers["change_pct"] == 16.7

    first_new = next(
        t for t in year_txns if t.text == year.SUBSCRIPTION_TEXT
        and t.day == year.SUBSCRIPTION_INCREASE
    )
    assert change.fingerprint == fingerprint(
        "price_change", {"series": "StreamFlix", "currency": "TND", "first_new": first_new.ref}
    )


def test_missed_salary_is_the_only_missed_payment(year_txns):
    (missed,) = _of_type(detect_recurring(year_txns, as_of=AS_OF), "missed_recurring")

    assert missed.numbers["series"] == "Employer"
    assert missed.period.start == date(2026, 6, 1)
    assert missed.numbers["expected_amount_minor"] == year.SALARY[1]


def test_overdue_payment_after_the_last_one():
    series = [txn(f"2026-{m:02d}-10", -50_000, entity="Gym") for m in range(1, 10)]

    late = _of_type(detect_recurring(series, as_of=date(2026, 12, 31)), "missed_recurring")
    within_grace = _of_type(
        detect_recurring(series, as_of=date(2026, 10, 14)), "missed_recurring"
    )

    assert [f.period.start for f in late] == [date(2026, 10, 10)]  # only the first
    assert within_grace == []


def test_unlinked_descriptions_are_grouped_by_normalized_text():
    texts = ["NETFLOX 01", "Netflox #2", "NETFLOX", "netflox"]
    series = [txn(f"2026-0{m}-03", -9_000, text=text) for m, text in enumerate(texts, 1)]

    (recurring,) = _of_type(detect_recurring(series, as_of=date(2026, 4, 3)), "recurring")

    assert recurring.numbers["series"] == "NETFLOX"
    assert recurring.numbers["occurrences"] == 4


def test_fingerprints_survive_a_database_rebuild(year_txns):
    rebuilt = [replace(t, event_id=t.event_id + 10_000) for t in year_txns]

    before = {f.fingerprint for f in detect_recurring(year_txns, as_of=AS_OF)}
    after = {f.fingerprint for f in detect_recurring(rebuilt, as_of=AS_OF)}

    assert before == after

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from factories import txn

from ayin.analysis.data import data_coverage, load_transactions
from ayin.analysis.findings import fingerprint
from ayin.analysis.money import format_minor
from ayin.analysis.periods import Period, add_months, complete_months, month_period
from ayin.analysis.stats import mad, median_minor, modified_z
from ayin.connectors.csv_bank import import_csv
from ayin.connectors.profiles.fake_bank_tn import PROFILE
from ayin.merchants.linker import link_entities

JANUARY_SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "bank"


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([1, 2, 3], 2),
        ([10, 13], 12),  # 11.5 -> 12
        ([-10, -13], -12),  # -11.5 -> -12 (ties away from zero)
        ([0, 1], 1),
        ([5], 5),
    ],
)
def test_median_minor_is_an_int_rounded_away_from_zero(values, expected):
    result = median_minor(values)
    assert result == expected
    assert isinstance(result, int)


def test_median_minor_rejects_empty():
    with pytest.raises(ValueError):
        median_minor([])


def test_mad_and_modified_z():
    assert mad([1, 2, 3, 4, 100]) == 1
    assert modified_z(100, 3, 1) == pytest.approx(0.6745 * 97)
    assert modified_z(100, 3, 0) is None


@pytest.mark.parametrize(
    ("amount", "currency", "plus", "expected"),
    [
        (3_200_000, "TND", False, "3,200.000 TND"),
        (-29_900, "TND", False, "-29.900 TND"),
        (1_234, "EUR", True, "+12.34 EUR"),
        (5, "JPY", False, "5 JPY"),
        (5, "XYZ", False, "5 minor units XYZ"),
    ],
)
def test_format_minor(amount, currency, plus, expected):
    assert format_minor(amount, currency, plus=plus) == expected


def test_calendar_helpers():
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2026, 12, 15), 1) == date(2027, 1, 15)
    assert month_period("2026-02") == Period(date(2026, 2, 1), date(2026, 2, 28))
    coverage = Period(date(2026, 1, 1), date(2026, 3, 30))
    assert complete_months(coverage) == ["2026-01", "2026-02"]


def test_fingerprint_depends_only_on_type_and_identity():
    base = fingerprint("anomaly", {"ref": "bank_csv:ref:R1", "currency": "TND"})

    assert base == fingerprint("anomaly", {"currency": "TND", "ref": "bank_csv:ref:R1"})
    assert base != fingerprint("anomaly", {"ref": "bank_csv:ref:R2", "currency": "TND"})
    assert base != fingerprint("price_change", {"ref": "bank_csv:ref:R1", "currency": "TND"})


def test_data_coverage():
    txns = [txn("2026-03-05", -1), txn("2026-01-02", -1), txn("2026-02-10", -1)]
    assert data_coverage(txns) == Period(date(2026, 1, 2), date(2026, 3, 5))


def test_load_transactions_joins_entity_and_category(db_conn):
    import_csv(db_conn, JANUARY_SAMPLES / "fake_bank_part1.csv", PROFILE)
    link_entities(db_conn)

    txns = load_transactions(db_conn)
    salary = next(t for t in txns if t.text == "Salaire Société")
    kitab = next(t for t in txns if t.text == "Librairie Al Kitab")

    assert (salary.entity, salary.category) == ("Employer", "income")
    assert salary.day == date(2026, 1, 1)  # local date, although ts_utc is 2025-12-31
    assert salary.ref.startswith("bank_csv:ref:")
    assert (kitab.entity, kitab.category) == (None, "uncategorized")
    assert all(isinstance(t.amount_minor, int) for t in txns)


def test_load_transactions_prefers_merchant_over_counterparty(db_conn):
    import_csv(db_conn, JANUARY_SAMPLES / "fake_bank_part1.csv", PROFILE)
    link_entities(db_conn)
    cafe_id = db_conn.execute(
        "SELECT event_id FROM event_entities l JOIN entities en ON en.id = l.entity_id "
        "WHERE en.canonical_name = 'Café de la Place' LIMIT 1"
    ).fetchone()["event_id"]
    db_conn.execute(
        "INSERT INTO entities (kind, canonical_name, category) VALUES ('counterparty', 'X', 'y')"
    )
    db_conn.execute(
        "INSERT INTO event_entities (event_id, entity_id, role, method) "
        "SELECT ?, id, 'counterparty', 'manual' FROM entities WHERE canonical_name = 'X'",
        (cafe_id,),
    )

    loaded = next(t for t in load_transactions(db_conn) if t.event_id == cafe_id)

    assert loaded.entity == "Café de la Place"
    assert len([t for t in load_transactions(db_conn) if t.event_id == cafe_id]) == 1


def test_txn_ref_ignores_event_id():
    original = txn("2026-01-01", -1)
    rebuilt = replace(original, event_id=999)
    assert original.ref == rebuilt.ref

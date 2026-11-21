from dataclasses import replace
from pathlib import Path

from ayin.connectors.csv_bank import import_csv
from ayin.connectors.profiles.base import BankProfile
from ayin.connectors.profiles.fake_bank_tn import PROFILE
from ayin.generators.fake_bank import generate

SAMPLES_DIR = Path(__file__).resolve().parents[1] / "samples" / "bank"


def _count_events(db_conn) -> int:
    return db_conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]


def test_committed_samples_are_importable(db_conn):
    # Exercises the real committed fake files, not just freshly generated ones.
    result1 = import_csv(db_conn, SAMPLES_DIR / "fake_bank_part1.csv", PROFILE)
    result2 = import_csv(db_conn, SAMPLES_DIR / "fake_bank_part2.csv", PROFILE)

    assert result1.inserted > 0
    assert result2.inserted > 0
    assert result1.errors and result2.errors  # the deliberately malformed rows


def test_overlapping_files_do_not_double_count(db_conn, tmp_path):
    path1, path2 = generate(tmp_path)

    result1 = import_csv(db_conn, path1, PROFILE)
    result2 = import_csv(db_conn, path2, PROFILE)

    # Every transaction shared by both files has a stable reference number,
    # so it is inserted once from file 1 and recognized as a duplicate
    # when file 2 is imported.
    assert result2.duplicates > 0
    assert _count_events(db_conn) == result1.inserted + result2.inserted


def test_same_day_identical_transactions_are_not_collapsed(db_conn, tmp_path):
    path1, _ = generate(tmp_path)
    import_csv(db_conn, path1, PROFILE)

    rows = db_conn.execute(
        """
        SELECT id FROM events
        WHERE ts = '2026-01-10T00:00:00'
          AND text = 'Café de la Place'
          AND amount_minor = -12500
        """
    ).fetchall()

    assert len(rows) == 2


def test_malformed_rows_are_skipped_not_inserted(db_conn, tmp_path):
    path1, path2 = generate(tmp_path)

    result1 = import_csv(db_conn, path1, PROFILE)
    result2 = import_csv(db_conn, path2, PROFILE)

    assert len(result1.errors) == 1
    assert "invalide" in result1.errors[0].raw["Libellé"]

    assert len(result2.errors) == 2
    error_messages_rows = [e.raw for e in result2.errors]
    assert any("numérique" in r["Libellé"] for r in error_messages_rows)

    # malformed rows must not show up as events
    assert _count_events(db_conn) == result1.inserted + result2.inserted


def test_decimal_and_date_parsing(db_conn, tmp_path):
    path1, _ = generate(tmp_path)
    import_csv(db_conn, path1, PROFILE)

    salary = db_conn.execute(
        "SELECT * FROM events WHERE text = 'Salaire Société'"
    ).fetchone()

    assert salary["amount_minor"] == 2_500_000
    assert salary["currency"] == "TND"
    assert salary["ts"] == "2026-01-01T00:00:00"
    assert salary["ts_utc"] == "2025-12-31T23:00:00Z"


def test_occurrence_counter_fallback_without_reference(db_conn, tmp_path):
    # A profile for a bank whose export has no transaction-reference column:
    # dedup must fall back to date+description+amount+occurrence-index.
    profile_no_ref = replace(PROFILE, name="fake_bank_tn_no_ref", reference_column=None)
    path1, path2 = generate(tmp_path)

    result1 = import_csv(db_conn, path1, profile_no_ref)
    twin_rows = db_conn.execute(
        """
        SELECT id FROM events
        WHERE ts = '2026-01-10T00:00:00'
          AND text = 'Café de la Place'
          AND amount_minor = -12500
        """
    ).fetchall()
    assert len(twin_rows) == 2

    result2 = import_csv(db_conn, path2, profile_no_ref)
    assert result2.duplicates > 0
    assert _count_events(db_conn) == result1.inserted + result2.inserted


def test_reimporting_same_file_is_noop(db_conn):
    first = import_csv(db_conn, SAMPLES_DIR / "fake_bank_part1.csv", PROFILE)
    count_after_first = _count_events(db_conn)

    second = import_csv(db_conn, SAMPLES_DIR / "fake_bank_part1.csv", PROFILE)

    assert second.inserted == 0
    assert second.duplicates == first.inserted
    assert _count_events(db_conn) == count_after_first


def test_debit_credit_columns(db_conn, tmp_path):
    profile = BankProfile(
        name="fake_bank_debit_credit",
        delimiter=",",
        date_format="%Y-%m-%d",
        decimal_separator=".",
        encoding="utf-8",
        currency="EUR",
        decimal_places=2,
        tz_offset="+00:00",
        date_column="date",
        description_column="description",
        reference_column="ref",
        debit_column="debit",
        credit_column="credit",
    )
    csv_path = tmp_path / "debit_credit.csv"
    csv_path.write_text(
        "date,ref,description,debit,credit\n"
        "2026-02-01,R1,Salary,,2000.00\n"
        "2026-02-02,R2,Rent,800.00,\n",
        encoding="utf-8",
    )

    result = import_csv(db_conn, csv_path, profile)
    assert result.inserted == 2
    assert not result.errors

    salary = db_conn.execute("SELECT * FROM events WHERE text = 'Salary'").fetchone()
    rent = db_conn.execute("SELECT * FROM events WHERE text = 'Rent'").fetchone()

    assert salary["amount_minor"] == 200_000
    assert rent["amount_minor"] == -80_000

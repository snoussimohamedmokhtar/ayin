def test_init_schema_creates_expected_tables(db_conn):
    rows = db_conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    tables = {row["name"] for row in rows}

    assert {"events", "import_batches", "entities", "event_entities"} <= tables


def test_init_schema_is_idempotent(db_conn):
    from ayin.db import init_schema

    init_schema(db_conn)  # should not raise on a second call


def test_events_amount_requires_currency(db_conn):
    import sqlite3

    import pytest

    with pytest.raises(sqlite3.IntegrityError):
        db_conn.execute(
            """
            INSERT INTO events (
                ts, tz_offset, ts_utc, ts_precision, source, type,
                amount_minor, currency, dedup_key, source_file
            ) VALUES (
                '2026-11-21T00:00:00', '+01:00', '2026-11-20T23:00:00Z', 'day',
                'bank_csv', 'transaction', 1000, NULL, 'k1', 'f.csv'
            )
            """
        )

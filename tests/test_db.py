import sqlite3

import pytest
from factories import account_id

from ayin.db import init_schema


def _insert_event(conn, dedup_key: str) -> int:
    cur = conn.execute(
        """
        INSERT INTO events (
            ts, tz_offset, ts_utc, ts_precision, source, type,
            amount_minor, currency, dedup_key, source_file, account_id
        ) VALUES (
            '2026-11-21T00:00:00', '+01:00', '2026-11-20T23:00:00Z', 'day',
            'bank_csv', 'transaction', -1000, 'TND', ?, 'f.csv', ?
        )
        """,
        (dedup_key, account_id(conn, "bank")),
    )
    return cur.lastrowid


def _insert_entity(conn, kind: str, name: str) -> int:
    cur = conn.execute(
        "INSERT INTO entities (kind, canonical_name) VALUES (?, ?)", (kind, name)
    )
    return cur.lastrowid


def _link(conn, event_id: int, entity_id: int, role: str, method: str = "rule") -> None:
    conn.execute(
        "INSERT INTO event_entities (event_id, entity_id, role, method) VALUES (?, ?, ?, ?)",
        (event_id, entity_id, role, method),
    )


def test_init_schema_creates_expected_tables(db_conn):
    rows = db_conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    tables = {row["name"] for row in rows}

    assert {"events", "import_batches", "entities", "event_entities"} <= tables


def test_init_schema_is_idempotent(db_conn):
    init_schema(db_conn)  # should not raise on a second call


def test_events_amount_requires_currency(db_conn):
    with pytest.raises(sqlite3.IntegrityError):
        db_conn.execute(
            """
            INSERT INTO events (
                ts, tz_offset, ts_utc, ts_precision, source, type,
                amount_minor, currency, dedup_key, source_file, account_id
            ) VALUES (
                '2026-11-21T00:00:00', '+01:00', '2026-11-20T23:00:00Z', 'day',
                'bank_csv', 'transaction', 1000, NULL, 'k1', 'f.csv', ?
            )
            """,
            (account_id(db_conn, "bank"),),
        )


def test_at_most_one_merchant_per_event(db_conn):
    event_id = _insert_event(db_conn, "k1")
    first = _insert_entity(db_conn, "merchant", "A")
    second = _insert_entity(db_conn, "merchant", "B")
    _link(db_conn, event_id, first, "merchant")

    with pytest.raises(sqlite3.IntegrityError):
        _link(db_conn, event_id, second, "merchant")


def test_one_per_role_allows_merchant_and_counterparty_together(db_conn):
    event_id = _insert_event(db_conn, "k1")
    merchant = _insert_entity(db_conn, "merchant", "A")
    counterparty = _insert_entity(db_conn, "counterparty", "B")

    _link(db_conn, event_id, merchant, "merchant")
    _link(db_conn, event_id, counterparty, "counterparty")


def test_other_roles_may_have_several_entities(db_conn):
    event_id = _insert_event(db_conn, "k1")
    first = _insert_entity(db_conn, "person", "A")
    second = _insert_entity(db_conn, "person", "B")

    _link(db_conn, event_id, first, "recipient")
    _link(db_conn, event_id, second, "recipient")


def test_link_method_is_constrained(db_conn):
    event_id = _insert_event(db_conn, "k1")
    entity_id = _insert_entity(db_conn, "merchant", "A")

    with pytest.raises(sqlite3.IntegrityError):
        _link(db_conn, event_id, entity_id, "merchant", method="guess")

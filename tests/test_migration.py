"""Schema version 0 -> 1 (accounts), on fake databases only."""

import json
import sqlite3
from pathlib import Path

import pytest

from ayin import migrations
from ayin.db import get_connection, init_schema
from ayin.migrations import MigrationError

SCHEMA_V0 = (Path(__file__).parent / "schema_v0.sql").read_text(encoding="utf-8")


def _event(conn, source, key, metadata=None, *, amount=None):
    return conn.execute(
        "INSERT INTO events (ts, tz_offset, ts_utc, ts_precision, source, type, amount_minor,"
        " currency, metadata, dedup_key, source_file)"
        " VALUES ('2026-01-01T10:00:00', '+01:00', '2026-01-01T09:00:00Z', 'second', ?, 't', ?,"
        " ?, ?, ?, 'f')",
        (source, amount, "TND" if amount else None, json.dumps(metadata or {}), key),
    ).lastrowid


def make_v0(path: Path) -> sqlite3.Connection:
    conn = get_connection(str(path))
    conn.executescript(SCHEMA_V0)
    bank = _event(conn, "bank_csv", "b1", {"profile": "x"}, amount=-500)
    _event(conn, "bank_csv", "b2", {"profile": "x"}, amount=-700)
    _event(conn, "winlog", "w1", {"log": "System"})
    _event(conn, "social", "s1", {"platform": "tiktok", "stream": "views"})
    _event(conn, "social", "s2", {"platform": "tiktok", "stream": "logins"})
    _event(conn, "social", "i1", {"platform": "instagram", "stream": "views"})
    entity = conn.execute("INSERT INTO entities (kind, canonical_name) VALUES ('merchant', 'A')")
    conn.execute(
        "INSERT INTO event_entities (event_id, entity_id, role, method)"
        " VALUES (?, ?, 'merchant', 'rule')",
        (bank, entity.lastrowid),
    )
    conn.execute(
        "INSERT INTO analysis_runs (as_of, ran_at, txn_count, finding_count)"
        " VALUES ('2026-01-01', '2026-01-02T00:00:00', 2, 1)"
    )
    conn.execute(
        "INSERT INTO insights (fingerprint, type, period_start, period_end, payload, status, note,"
        " first_seen, last_seen, updated_at, last_run_id)"
        " VALUES ('fp1', 'anomaly', '2026-01-01', '2026-01-31', '{}', 'accepted', 'keep', 'a', 'b',"
        " 'c', 1)"
    )
    conn.execute("INSERT INTO insight_evidence VALUES (1, 'bank_csv', 'b1')")
    conn.execute("INSERT INTO insight_evidence VALUES (1, 'social', 's1')")
    conn.execute("INSERT INTO insight_evidence VALUES (1, 'social', 'gone')")
    conn.commit()
    return conn


def _columns(conn, table):
    return [(r[1], r[2], r[3], r[4], r[5]) for r in conn.execute(f"PRAGMA table_info({table})")]


def _counts(conn):
    return {
        t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("events", "entities", "event_entities", "insights", "insight_evidence")
    }


@pytest.fixture
def old_db(tmp_path):
    conn = make_v0(tmp_path / "ayin.db")
    yield conn
    conn.close()


def test_the_migration_keeps_every_row_and_assigns_main_accounts(old_db, tmp_path):
    before = _counts(old_db)
    ids = [r[0] for r in old_db.execute("SELECT id FROM events ORDER BY id")]

    init_schema(old_db)

    assert _counts(old_db) == before
    assert [r[0] for r in old_db.execute("SELECT id FROM events ORDER BY id")] == ids
    accounts = {r["label"]: r["platform"] for r in old_db.execute("SELECT * FROM accounts")}
    assert accounts == {
        "bank-main": "bank",
        "windows-main": "windows",
        "tiktok-main": "tiktok",
        "instagram-main": "instagram",
    }
    per_label = dict(
        old_db.execute(
            "SELECT a.label, COUNT(*) FROM events e JOIN accounts a ON a.id = e.account_id"
            " GROUP BY a.label"
        ).fetchall()
    )
    assert per_label == {"bank-main": 2, "windows-main": 1, "tiktok-main": 2, "instagram-main": 1}
    assert all(r["identity_hash"] is None for r in old_db.execute("SELECT * FROM accounts"))
    assert old_db.execute("PRAGMA user_version").fetchone()[0] == migrations.SCHEMA_VERSION
    assert old_db.execute("PRAGMA foreign_key_check").fetchall() == []
    link = old_db.execute("SELECT COUNT(*) FROM event_entities").fetchone()[0]
    assert link == 1


def test_reviews_survive_and_evidence_gets_its_account(old_db):
    init_schema(old_db)

    row = old_db.execute("SELECT status, note, account FROM insights").fetchone()
    assert (row["status"], row["note"], row["account"]) == ("accepted", "keep", None)
    evidence = {
        (r["source"], r["dedup_key"]): r["account"]
        for r in old_db.execute("SELECT * FROM insight_evidence")
    }
    assert evidence == {
        ("bank_csv", "b1"): "bank-main",
        ("social", "s1"): "tiktok-main",
        ("social", "gone"): "",  # evidence whose event is no longer there keeps no account
    }


def test_a_migrated_database_has_the_same_shape_as_a_new_one(old_db, tmp_path):
    init_schema(old_db)
    fresh = get_connection(str(tmp_path / "fresh.db"))
    init_schema(fresh)

    for table in ("events", "accounts", "insights", "insight_evidence"):
        assert _columns(old_db, table) == _columns(fresh, table), table

    def indexes(conn):
        return sorted(
            (r["name"], r["sql"])
            for r in conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"
            )
        )

    assert indexes(old_db) == indexes(fresh)
    fresh.close()


def test_a_backup_is_made_with_the_old_content_and_not_overwritten(old_db, tmp_path):
    init_schema(old_db)

    backup = tmp_path / "ayin.db.bak-v0"
    assert backup.exists()
    copy = sqlite3.connect(backup)
    assert copy.execute("PRAGMA user_version").fetchone()[0] == 0
    assert copy.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 6
    copy.close()
    assert backup_names(tmp_path) == ["ayin.db", "ayin.db.bak-v0"]


def backup_names(folder):
    return sorted(p.name for p in folder.iterdir())


def test_migrating_again_changes_nothing(old_db, tmp_path):
    init_schema(old_db)
    snapshot = _counts(old_db), [tuple(r) for r in old_db.execute("SELECT * FROM accounts")]

    init_schema(old_db)
    init_schema(old_db)

    assert (
        _counts(old_db),
        [tuple(r) for r in old_db.execute("SELECT * FROM accounts")],
    ) == snapshot
    assert backup_names(tmp_path) == ["ayin.db", "ayin.db.bak-v0"]


def test_a_failed_check_rolls_everything_back(old_db, tmp_path, monkeypatch):
    def fail(conn, before):
        raise MigrationError("row counts changed in 1 tables: events")

    monkeypatch.setattr(migrations, "_verify", fail)
    before = _counts(old_db)

    with pytest.raises(MigrationError) as caught:
        init_schema(old_db)

    assert "not changed" in str(caught.value)
    assert _counts(old_db) == before
    assert old_db.execute("PRAGMA user_version").fetchone()[0] == 0
    assert "account_id" not in [r[1] for r in old_db.execute("PRAGMA table_info(events)")]
    assert (
        old_db.execute("SELECT name FROM sqlite_master WHERE name = 'accounts'").fetchone() is None
    )
    assert old_db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert (tmp_path / "ayin.db.bak-v0").exists()


def test_a_sql_error_mid_migration_rolls_back(old_db, monkeypatch):
    def boom(conn):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(migrations, "_rebuild_evidence", boom)
    before = _counts(old_db)

    with pytest.raises(MigrationError):
        init_schema(old_db)

    assert _counts(old_db) == before
    assert old_db.execute("PRAGMA user_version").fetchone()[0] == 0
    init_schema_ok = migrations.needs_migration(old_db)
    assert init_schema_ok


def test_then_it_works_once_the_fault_is_gone(old_db, monkeypatch):
    monkeypatch.setattr(migrations, "_rebuild_evidence", lambda c: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        init_schema(old_db)
    monkeypatch.undo()

    init_schema(old_db)

    assert old_db.execute("PRAGMA user_version").fetchone()[0] == 1


def test_an_empty_old_database_migrates(tmp_path):
    conn = get_connection(str(tmp_path / "e.db"))
    conn.executescript(SCHEMA_V0)

    init_schema(conn)

    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1


def test_a_newer_database_is_refused(tmp_path):
    conn = get_connection(str(tmp_path / "n.db"))
    conn.execute("PRAGMA user_version = 99")

    with pytest.raises(MigrationError, match="newer"):
        init_schema(conn)


def test_an_account_is_required_and_dedup_is_per_account(db_conn):
    a = db_conn.execute("INSERT INTO accounts (platform, label) VALUES ('tiktok', 'a')").lastrowid
    b = db_conn.execute("INSERT INTO accounts (platform, label) VALUES ('tiktok', 'b')").lastrowid
    sql = (
        "INSERT INTO events (ts, tz_offset, ts_utc, source, type, dedup_key, source_file,"
        " account_id) VALUES ('2026-01-01T00:00:00', '+00:00', '2026-01-01T00:00:00Z', 'social',"
        " 'view', 'k', 'f', ?)"
    )
    db_conn.execute(sql, (a,))
    db_conn.execute(sql, (b,))  # the same key in another account is fine

    with pytest.raises(sqlite3.IntegrityError):
        db_conn.execute(sql, (a,))
    with pytest.raises(sqlite3.IntegrityError):
        db_conn.execute(sql, (None,))

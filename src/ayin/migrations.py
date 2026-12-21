"""Schema versions and the one-way migrations between them.

Version 0 is every database made before accounts existed (no `user_version`). Version 1 adds
`accounts`, `events.account_id`, `insights.account` and `insight_evidence.account`.

A migration is made to be safe on a database that holds years of imports:
- the file is first copied with SQLite's backup API (the copy is never overwritten);
- the work happens in one transaction;
- before it is committed, `integrity_check` and `foreign_key_check` must be clean and the row
  counts of events, entities, links, insights and evidence must be exactly what they were;
- any problem rolls everything back. Messages say what failed, never what the data held.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

SCHEMA_VERSION = 1
COUNTED_TABLES = ("events", "entities", "event_entities", "insights", "insight_evidence")

# The events table as version 1 defines it (frozen: later versions get their own migration).
_EVENTS_V1 = """
CREATE TABLE events_v1 (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT    NOT NULL,
    tz_offset       TEXT    NOT NULL,
    ts_utc          TEXT    NOT NULL,
    ts_precision    TEXT    NOT NULL DEFAULT 'day'
                        CHECK (ts_precision IN ('day', 'second')),
    source          TEXT    NOT NULL,
    type            TEXT    NOT NULL,
    amount_minor    INTEGER,
    currency        TEXT,
    value           REAL,
    unit            TEXT,
    text            TEXT,
    metadata        TEXT    NOT NULL DEFAULT '{}',
    dedup_key       TEXT    NOT NULL,
    source_file     TEXT    NOT NULL,
    source_line     INTEGER,
    import_batch_id INTEGER REFERENCES import_batches(id),
    account_id      INTEGER NOT NULL REFERENCES accounts(id),
    created_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    CHECK (
        (amount_minor IS NULL OR currency IS NOT NULL)
    )
)
"""
_EVENT_COLUMNS = (
    "id, ts, tz_offset, ts_utc, ts_precision, source, type, amount_minor, currency, value, "
    "unit, text, metadata, dedup_key, source_file, source_line, import_batch_id"
)

_EVIDENCE_V1 = """
CREATE TABLE insight_evidence_v1 (
    insight_id      INTEGER NOT NULL REFERENCES insights(id) ON DELETE CASCADE,
    source          TEXT    NOT NULL,
    account         TEXT    NOT NULL DEFAULT '',
    dedup_key       TEXT    NOT NULL,
    PRIMARY KEY (insight_id, source, account, dedup_key)
)
"""


class MigrationError(Exception):
    """The migration did not happen. The database is as it was. Messages carry no data."""


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "other"


def platform_of(source: str, metadata_platform: str | None) -> str:
    """The platform an old event belongs to, from what it already records."""
    if source == "social":
        return _slug(metadata_platform or "social")
    if source == "winlog":
        return "windows"
    if source == "bank_csv":
        return "bank"
    return _slug(source)


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
        is not None
    )


def user_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def needs_migration(conn: sqlite3.Connection) -> bool:
    return user_version(conn) < 1 and _table_exists(conn, "events")


def _database_file(conn: sqlite3.Connection) -> Path | None:
    row = conn.execute("PRAGMA database_list").fetchone()
    return Path(row[2]) if row and row[2] else None


def backup_path(source: Path, version: int) -> Path:
    candidate = source.with_name(f"{source.name}.bak-v{version}")
    number = 1
    while candidate.exists():
        number += 1
        candidate = source.with_name(f"{source.name}.bak-v{version}-{number}")
    return candidate


def _backup(conn: sqlite3.Connection, version: int) -> Path | None:
    file = _database_file(conn)
    if file is None:
        return None  # an in-memory database has nothing to protect
    target = backup_path(file, version)
    copy = sqlite3.connect(target)
    try:
        conn.commit()
        conn.backup(copy)
    finally:
        copy.close()
    return target


def _counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in COUNTED_TABLES
        if _table_exists(conn, table)
    }


def _create_accounts(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE accounts (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            platform        TEXT    NOT NULL,
            label           TEXT    NOT NULL UNIQUE,
            identity_hash   TEXT,
            created_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        )
        """
    )


def _assign_accounts(conn: sqlite3.Connection) -> dict[tuple[str, str], int]:
    """One `<platform>-main` account per (source, platform) found. Returns the ids."""
    found = conn.execute(
        "SELECT DISTINCT source, json_extract(metadata, '$.platform') AS platform FROM events"
        " ORDER BY source, platform"
    ).fetchall()
    ids: dict[tuple[str, str], int] = {}
    by_platform: dict[str, int] = {}
    for row in found:
        platform = platform_of(row["source"], row["platform"])
        if platform not in by_platform:
            by_platform[platform] = conn.execute(
                "INSERT INTO accounts (platform, label) VALUES (?, ?)",
                (platform, f"{platform}-main"),
            ).lastrowid
        ids[(row["source"], row["platform"] or "")] = by_platform[platform]
    return ids


def _rebuild_events(conn: sqlite3.Connection, ids: dict[tuple[str, str], int]) -> None:
    conn.execute(_EVENTS_V1)
    conn.execute("CREATE TEMP TABLE account_of (source TEXT, platform TEXT, account_id INTEGER)")
    conn.executemany(
        "INSERT INTO account_of VALUES (?, ?, ?)", [(s, p, a) for (s, p), a in ids.items()]
    )
    conn.execute(
        f"""
        INSERT INTO events_v1 ({_EVENT_COLUMNS}, account_id, created_at)
        SELECT {", ".join("e." + c.strip() for c in _EVENT_COLUMNS.split(","))},
               a.account_id, e.created_at
        FROM events e
        JOIN account_of a ON a.source = e.source
                         AND a.platform = COALESCE(json_extract(e.metadata, '$.platform'), '')
        """
    )
    conn.execute("DROP TABLE account_of")
    conn.execute("DROP TABLE events")
    conn.execute("ALTER TABLE events_v1 RENAME TO events")


def _rebuild_evidence(conn: sqlite3.Connection) -> None:
    conn.execute(_EVIDENCE_V1)
    conn.execute(
        """
        INSERT INTO insight_evidence_v1 (insight_id, source, account, dedup_key)
        SELECT v.insight_id, v.source,
               COALESCE((SELECT a.label FROM events e JOIN accounts a ON a.id = e.account_id
                         WHERE e.source = v.source AND e.dedup_key = v.dedup_key
                         ORDER BY a.id LIMIT 1), ''),
               v.dedup_key
        FROM insight_evidence v
        """
    )
    conn.execute("DROP TABLE insight_evidence")
    conn.execute("ALTER TABLE insight_evidence_v1 RENAME TO insight_evidence")


def _verify(conn: sqlite3.Connection, before: dict[str, int]) -> None:
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise MigrationError("the integrity check failed after the migration")
    problems = conn.execute("PRAGMA foreign_key_check").fetchall()
    if problems:
        raise MigrationError(f"{len(problems)} foreign key problems after the migration")
    after = _counts(conn)
    changed = [t for t in before if before[t] != after.get(t)]
    if changed:
        raise MigrationError(f"row counts changed in {len(changed)} tables: {', '.join(changed)}")
    orphans = conn.execute(
        "SELECT COUNT(*) FROM events WHERE account_id NOT IN (SELECT id FROM accounts)"
    ).fetchone()[0]
    if orphans:
        raise MigrationError(f"{orphans} events have no account")


def migrate_to_v1(conn: sqlite3.Connection) -> Path | None:
    """Migrate a version 0 database. Returns the backup file (None for in-memory databases).

    Idempotent: a database already at version 1 is left alone.
    """
    if not needs_migration(conn):
        return None
    try:
        backup = _backup(conn, 0)
    except (sqlite3.Error, OSError) as exc:
        raise MigrationError(
            f"cannot make a backup before migrating ({type(exc).__name__}); nothing was changed"
        ) from None
    before = _counts(conn)
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")  # needed to rebuild a referenced table
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            _create_accounts(conn)
            _rebuild_events(conn, _assign_accounts(conn))
            _rebuild_evidence_if_present(conn)
            if _table_exists(conn, "insights") and not _has_column(conn, "insights", "account"):
                conn.execute("ALTER TABLE insights ADD COLUMN account TEXT")
            _verify(conn, before)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    except MigrationError as exc:
        raise MigrationError(f"{exc}. The database was not changed.") from None
    except sqlite3.Error as exc:
        raise MigrationError(
            f"the migration failed ({type(exc).__name__}). The database was not changed."
        ) from None
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    return backup


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(row[1] == column for row in conn.execute(f"PRAGMA table_info({table})"))


def _rebuild_evidence_if_present(conn: sqlite3.Connection) -> None:
    if _table_exists(conn, "insight_evidence"):
        _rebuild_evidence(conn)

"""SQLite connection + schema setup for the Ayin events store."""

from __future__ import annotations

import sqlite3
from importlib import resources
from pathlib import Path

from ayin.migrations import SCHEMA_VERSION, MigrationError, migrate_to_v1, user_version


def get_connection(path: str) -> sqlite3.Connection:
    """Open a SQLite connection with sane defaults and foreign keys on."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.row_factory = sqlite3.Row
    return conn


def init_schema(conn: sqlite3.Connection) -> Path | None:
    """Create all tables/indexes if they don't already exist; migrate an older database.

    Returns the backup file if a migration was done. Raises MigrationError if a migration is
    needed and cannot be done safely.
    """
    version = user_version(conn)
    if version > SCHEMA_VERSION:
        raise MigrationError("this database was made by a newer version of Ayin")
    backup = migrate_to_v1(conn)
    schema_sql = resources.files("ayin").joinpath("schema.sql").read_text(encoding="utf-8")
    conn.executescript(schema_sql)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()
    return backup

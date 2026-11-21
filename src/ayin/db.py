"""SQLite connection + schema setup for the Ayin events store."""

from __future__ import annotations

import sqlite3
from importlib import resources


def get_connection(path: str) -> sqlite3.Connection:
    """Open a SQLite connection with sane defaults and foreign keys on."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.row_factory = sqlite3.Row
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    """Create all tables/indexes if they don't already exist."""
    schema_sql = resources.files("ayin").joinpath("schema.sql").read_text(encoding="utf-8")
    conn.executescript(schema_sql)
    conn.commit()

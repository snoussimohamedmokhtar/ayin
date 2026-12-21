"""Daily check-ins: mood and energy on a 1-5 scale, one row per date. No free text.

The values are the user's own and stay local. Nothing here ever puts a mood or energy value
into a message, an error or a log line.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta

SOURCE = "checkin"
LOW, HIGH = 1, 5
# A check-in made before this local hour counts for the previous calendar date, the same
# day boundary the daily features use.
DAY_START_HOUR = 5


class CheckinError(ValueError):
    """A user-facing problem. Messages never quote the values that were given."""


@dataclass(frozen=True)
class Checkin:
    day: date
    mood: int
    energy: int

    @property
    def source(self) -> str:
        return SOURCE

    @property
    def coverage_name(self) -> str:
        return SOURCE

    @property
    def account(self) -> str:
        """Check-ins belong to the person, not to an account."""
        return ""

    @property
    def dedup_key(self) -> str:
        return self.day.isoformat()

    @property
    def event_id(self) -> int:
        """Evidence id for findings. Negative so it never collides with an event row id."""
        return -self.day.toordinal()


def effective_date(now: datetime) -> date:
    """The calendar date a check-in made at `now` (local) counts for."""
    return (now - timedelta(hours=DAY_START_HOUR)).date()


def valid_score(value: object) -> bool:
    return type(value) is int and LOW <= value <= HIGH


def save_checkin(conn: sqlite3.Connection, day: date, mood: int, energy: int, *, now: datetime):
    """Insert or update the check-in of `day`. `created_at` keeps the first entry time."""
    if not (valid_score(mood) and valid_score(energy)):
        raise CheckinError(f"Mood and energy must be whole numbers from {LOW} to {HIGH}.")
    with conn:
        conn.execute(
            "INSERT INTO checkins (date, mood, energy, created_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(date) DO UPDATE SET mood = excluded.mood, energy = excluded.energy",
            (day.isoformat(), mood, energy, now.isoformat(timespec="seconds")),
        )


def load_checkins(conn: sqlite3.Connection) -> list[Checkin]:
    rows = conn.execute("SELECT date, mood, energy FROM checkins ORDER BY date").fetchall()
    return [Checkin(date.fromisoformat(r["date"]), r["mood"], r["energy"]) for r in rows]


def count_checkins(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM checkins").fetchone()[0]

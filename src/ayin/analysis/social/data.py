"""Loads social events for the analyzers. Only times, types and keyed hashes: no content."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime

from ayin.social import SOURCE


@dataclass(frozen=True, slots=True)
class SocialEvent:
    event_id: int  # display only: not stable across rebuilds
    dedup_key: str
    stream: str  # 'views', 'logins', 'dm', ...
    type: str
    local: datetime  # naive local wall-clock time, from `ts`
    utc: datetime  # aware, from `ts_utc`
    content: str | None  # keyed hash of the link, if any
    conversation: str | None
    direction: str | None  # sent / received / unknown (dm only)

    @property
    def source(self) -> str:
        return SOURCE

    @property
    def coverage_name(self) -> str:
        """Each stream is its own source for coverage: streams span very different periods."""
        return f"{SOURCE}:{self.stream}"

    @property
    def day(self) -> date:
        return self.local.date()


def load_social_events(conn: sqlite3.Connection) -> list[SocialEvent]:
    rows = conn.execute(
        """
        SELECT id, dedup_key, type, ts, ts_utc,
               json_extract(metadata, '$.stream') AS stream,
               json_extract(metadata, '$.content') AS content,
               json_extract(metadata, '$.conversation') AS conversation,
               json_extract(metadata, '$.direction') AS direction
        FROM events WHERE source = ?
        ORDER BY ts_utc, dedup_key
        """,
        (SOURCE,),
    )
    return [
        SocialEvent(
            event_id=row["id"],
            dedup_key=row["dedup_key"],
            stream=row["stream"],
            type=row["type"],
            local=datetime.fromisoformat(row["ts"]),
            utc=datetime.fromisoformat(row["ts_utc"].replace("Z", "+00:00")).astimezone(UTC),
            content=row["content"],
            conversation=row["conversation"],
            direction=row["direction"],
        )
        for row in rows
    ]

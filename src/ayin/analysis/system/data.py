"""Loads Windows event-log events for the system analyzers."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime

from ayin.connectors.winlog_json import SOURCE


@dataclass(frozen=True)
class SysEvent:
    event_id: int  # display only: not stable across rebuilds
    source: str
    dedup_key: str
    local: datetime  # naive local wall-clock time, from `ts`
    utc: datetime  # aware, from `ts_utc`; used for ordering and durations
    type: str
    provider: str
    app: str | None

    @property
    def day(self) -> date:
        return self.local.date()

    @property
    def ref(self) -> str:
        """Identity that survives a database rebuild, unlike event_id."""
        return f"{self.source}:{self.dedup_key}"


def sort_key(event: SysEvent) -> tuple[datetime, str]:
    # dedup_key breaks ties deterministically (event ids change on rebuild).
    return event.utc, event.dedup_key


def load_system_events(conn: sqlite3.Connection, source: str = SOURCE) -> list[SysEvent]:
    rows = conn.execute(
        "SELECT id, source, dedup_key, ts, ts_utc, type, metadata FROM events"
        " WHERE source = ? ORDER BY ts_utc, dedup_key",
        (source,),
    ).fetchall()
    events = []
    for row in rows:
        metadata = json.loads(row["metadata"])
        events.append(
            SysEvent(
                event_id=row["id"],
                source=row["source"],
                dedup_key=row["dedup_key"],
                local=datetime.fromisoformat(row["ts"]),
                utc=datetime.fromisoformat(row["ts_utc"].replace("Z", "+00:00")).astimezone(UTC),
                type=row["type"],
                provider=metadata.get("provider", ""),
                app=metadata.get("app"),
            )
        )
    return events

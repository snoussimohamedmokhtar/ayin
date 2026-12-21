"""Loads social events for the analyzers. Only times, types and keyed hashes: no content."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime

from ayin.accounts import list_accounts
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
    account: str = ""  # label of the account the event belongs to
    platform: str = ""
    own_dm: bool = False  # a DM whose other party is one of the person's own accounts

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
        SELECT e.id, e.dedup_key, e.type, e.ts, e.ts_utc, a.label AS account,
               a.platform AS platform,
               json_extract(e.metadata, '$.stream') AS stream,
               json_extract(e.metadata, '$.content') AS content,
               json_extract(e.metadata, '$.conversation') AS conversation,
               json_extract(e.metadata, '$.direction') AS direction,
               json_extract(e.metadata, '$.partner') AS partner
        FROM events e JOIN accounts a ON a.id = e.account_id
        WHERE e.source = ?
        ORDER BY e.ts_utc, e.dedup_key
        """,
        (SOURCE,),
    ).fetchall()
    own = {
        (a.platform, a.identity_hash) for a in list_accounts(conn) if a.identity_hash is not None
    }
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
            account=row["account"],
            platform=row["platform"],
            own_dm=row["partner"] is not None and (row["platform"], row["partner"]) in own,
        )
        for row in rows
    ]

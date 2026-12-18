"""Re-applies the event-id mapping to imported winlog events, and links crashing apps.

Run by `ayin winlog import` and `ayin link`, so mapping edits take effect
without re-importing. Like merchant linking: rule-made application links are
recomputed every run; manual ones are never touched.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from ayin.connectors.winlog_json import SOURCE
from ayin.connectors.winlog_mapping import WinlogMapping

APPLICATION = "application"


@dataclass(frozen=True)
class WinlogLinkResult:
    events: int
    retyped: int
    apps_linked: int
    manual_kept: int


def apply_winlog_mapping(
    conn: sqlite3.Connection, mapping: WinlogMapping | None = None, source: str = SOURCE
) -> WinlogLinkResult:
    mapping = mapping or WinlogMapping.from_config()
    rows = conn.execute(
        "SELECT id, type, metadata FROM events WHERE source = ? ORDER BY id", (source,)
    ).fetchall()
    manual = {
        row["event_id"]
        for row in conn.execute(
            "SELECT event_id FROM event_entities WHERE role = ? AND method != 'rule'",
            (APPLICATION,),
        )
    }
    retyped = linked = 0
    with conn:
        conn.execute(
            "DELETE FROM event_entities WHERE role = ? AND method = 'rule' AND event_id IN"
            " (SELECT id FROM events WHERE source = ?)",
            (APPLICATION, source),
        )
        entity_ids: dict[str, int] = {}
        for row in rows:
            meta = json.loads(row["metadata"])
            rule = mapping.rule_for(meta["log"], meta["provider"], meta["event_id"])
            new_type = rule.type if rule else "other"
            if new_type != row["type"]:
                conn.execute("UPDATE events SET type = ? WHERE id = ?", (new_type, row["id"]))
                retyped += 1
            app = meta.get("app")
            if rule is None or not rule.app or not app or row["id"] in manual:
                continue
            if app not in entity_ids:
                entity_ids[app] = _upsert_application(conn, app)
            conn.execute(
                "INSERT INTO event_entities (event_id, entity_id, role, method, detail)"
                " VALUES (?, ?, ?, 'rule', ?)",
                (row["id"], entity_ids[app], APPLICATION,
                 f"winlog:{meta['provider']}/{meta['event_id']}"),
            )
            linked += 1
    return WinlogLinkResult(
        events=len(rows), retyped=retyped, apps_linked=linked, manual_kept=len(manual)
    )


def _upsert_application(conn: sqlite3.Connection, name: str) -> int:
    conn.execute(
        "INSERT INTO entities (kind, canonical_name) VALUES (?, ?)"
        " ON CONFLICT (kind, canonical_name) DO NOTHING",
        (APPLICATION, name),
    )
    return conn.execute(
        "SELECT id FROM entities WHERE kind = ? AND canonical_name = ?", (APPLICATION, name)
    ).fetchone()["id"]

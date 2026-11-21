"""Links transaction events to merchant/counterparty entities."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field

from ayin.merchants.normalize import normalize_text
from ayin.merchants.rules import KINDS, EntityMatch, Matcher, RuleMatcher

MAX_EXAMPLES = 3
_ROLE_PLACEHOLDERS = ", ".join("?" * len(KINDS))


@dataclass(frozen=True)
class Conflict:
    event_id: int
    text: str
    candidates: tuple[EntityMatch, ...]


@dataclass
class LinkResult:
    linked: int = 0
    unmatched: int = 0
    skipped: int = 0  # events holding a link from a method this run doesn't own (e.g. manual)
    conflicts: list[Conflict] = field(default_factory=list)


@dataclass(frozen=True)
class UnmatchedGroup:
    normalized_text: str
    count: int
    examples: tuple[str, ...]


def link_entities(
    conn: sqlite3.Connection, matchers: Sequence[Matcher] | None = None
) -> LinkResult:
    if matchers is None:
        matchers = [RuleMatcher.from_config()]
    owned_methods = sorted({matcher.method for matcher in matchers})
    method_placeholders = ", ".join("?" * len(owned_methods))

    protected = {
        row["event_id"]
        for row in conn.execute(
            f"""
            SELECT DISTINCT event_id FROM event_entities
            WHERE role IN ({_ROLE_PLACEHOLDERS}) AND method NOT IN ({method_placeholders})
            """,
            (*KINDS, *owned_methods),
        )
    }
    events = conn.execute(
        "SELECT id, text FROM events WHERE type = 'transaction' ORDER BY id"
    ).fetchall()

    result = LinkResult()
    links: list[tuple[int, EntityMatch]] = []
    for event in events:
        if event["id"] in protected:
            result.skipped += 1
            continue
        outcome = _resolve(normalize_text(event["text"] or ""), matchers)
        if outcome is None:
            result.unmatched += 1
        elif isinstance(outcome, EntityMatch):
            links.append((event["id"], outcome))
            result.linked += 1
        else:
            result.conflicts.append(Conflict(event["id"], event["text"], outcome))

    with conn:
        conn.execute(
            f"""
            DELETE FROM event_entities
            WHERE role IN ({_ROLE_PLACEHOLDERS}) AND method IN ({method_placeholders})
            """,
            (*KINDS, *owned_methods),
        )
        entity_ids: dict[tuple[str, str], int] = {}
        for event_id, match in links:
            key = (match.kind, match.name)
            if key not in entity_ids:
                entity_ids[key] = _upsert_entity(conn, match)
            conn.execute(
                """
                INSERT INTO event_entities (event_id, entity_id, role, method, detail)
                VALUES (?, ?, ?, ?, ?)
                """,
                (event_id, entity_ids[key], match.kind, match.method, match.detail),
            )
    return result


def _resolve(
    normalized_text: str, matchers: Sequence[Matcher]
) -> EntityMatch | tuple[EntityMatch, ...] | None:
    if not normalized_text:
        return None
    for matcher in matchers:
        distinct: dict[tuple[str, str], EntityMatch] = {}
        for candidate in matcher.candidates(normalized_text):
            distinct.setdefault((candidate.kind, candidate.name), candidate)
        if len(distinct) == 1:
            return next(iter(distinct.values()))
        if len(distinct) > 1:
            return tuple(distinct.values())
    return None


def _upsert_entity(conn: sqlite3.Connection, match: EntityMatch) -> int:
    conn.execute(
        """
        INSERT INTO entities (kind, canonical_name, category) VALUES (?, ?, ?)
        ON CONFLICT (kind, canonical_name)
        DO UPDATE SET category = COALESCE(excluded.category, entities.category)
        """,
        (match.kind, match.name, match.category),
    )
    return conn.execute(
        "SELECT id FROM entities WHERE kind = ? AND canonical_name = ?",
        (match.kind, match.name),
    ).fetchone()["id"]


def list_unmatched(
    conn: sqlite3.Connection, limit: int | None = None
) -> list[UnmatchedGroup]:
    """Transaction descriptions with no merchant/counterparty link, most frequent first."""
    rows = conn.execute(
        f"""
        SELECT e.text FROM events e
        WHERE e.type = 'transaction'
          AND NOT EXISTS (
              SELECT 1 FROM event_entities l
              WHERE l.event_id = e.id AND l.role IN ({_ROLE_PLACEHOLDERS})
          )
        ORDER BY e.ts_utc, e.id
        """,
        KINDS,
    )
    counts: dict[str, int] = {}
    examples: dict[str, list[str]] = {}
    for row in rows:
        raw = row["text"] or ""
        key = normalize_text(raw)
        counts[key] = counts.get(key, 0) + 1
        seen = examples.setdefault(key, [])
        if raw not in seen and len(seen) < MAX_EXAMPLES:
            seen.append(raw)

    groups = sorted(
        (UnmatchedGroup(key, counts[key], tuple(examples[key])) for key in counts),
        key=lambda group: (-group.count, group.normalized_text),
    )
    return groups if limit is None else groups[:limit]

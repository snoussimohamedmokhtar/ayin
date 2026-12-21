"""Saving findings as insights, and reviewing them (accept / dismiss).

Findings are matched across runs by fingerprint. A re-run refreshes numbers and
last_seen but never touches status or note, so a dismissed insight stays dismissed.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from ayin.analysis.data import Txn
from ayin.analysis.findings import FINGERPRINT_VERSION, Finding
from ayin.analysis.pipeline import coverage
from ayin.analysis.social.data import SocialEvent
from ayin.analysis.system.data import SysEvent
from ayin.checkins import Checkin, valid_score

STATUSES = ("new", "accepted", "dismissed")
VIEWS = ("combined", "accounts", "all")
MIN_PREFIX = 6
SHORT_ID_LENGTH = 8


class InsightError(ValueError):
    """A user-facing problem: unknown/ambiguous id, bad status."""


@dataclass(frozen=True)
class SaveResult:
    run_id: int
    new: int
    updated: int
    unchanged: int
    stale: int  # insights stored earlier that this run did not produce


@dataclass(frozen=True)
class Insight:
    fingerprint: str
    type: str
    status: str
    note: str | None
    currency: str | None
    period_start: date
    period_end: date
    numbers: dict
    summary: str
    assumptions: tuple[str, ...]
    evidence: tuple[tuple[str, str], ...]  # (source, dedup_key), sorted
    first_seen: str
    last_seen: str
    updated_at: str
    current: bool  # produced by the latest run
    account: str | None = None  # label of a per-account insight; None = all accounts together

    @property
    def short_id(self) -> str:
        return self.fingerprint[:SHORT_ID_LENGTH]


def _timestamp(now: datetime) -> str:
    return now.isoformat(timespec="seconds")


def _payload(finding: Finding) -> str:
    return json.dumps(
        {
            "numbers": finding.numbers,
            "summary": finding.summary,
            "assumptions": list(finding.assumptions),
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _evidence_refs(
    finding: Finding, by_event_id: dict[int, Txn | SysEvent | SocialEvent]
) -> list[tuple[str, str, str]]:
    """(source, account label, dedup_key): the pair alone is not unique across accounts."""
    refs = {
        (by_event_id[i].source, by_event_id[i].account, by_event_id[i].dedup_key)
        for i in finding.evidence
    }
    return sorted(refs)


def save_run(
    conn: sqlite3.Connection,
    findings: Iterable[Finding],
    txns: list[Txn],
    *,
    as_of: date,
    now: datetime,
    system_events: Sequence[SysEvent] = (),
    social_events: Sequence[SocialEvent] = (),
    checkins: Sequence[Checkin] = (),
) -> SaveResult:
    """Record one analysis run and upsert its findings by fingerprint (one transaction).

    `txns`, `system_events` and `social_events` must be what the findings were computed from: it
    is how event ids in the evidence become (source, dedup_key) pairs.
    """
    findings = list(findings)
    by_event_id = {
        item.event_id: item for item in [*txns, *system_events, *social_events, *checkins]
    }
    stamp = _timestamp(now)
    counts = {"new": 0, "updated": 0, "unchanged": 0}

    with conn:
        # Only data up to as_of counts, whatever the caller passed in.
        sources = coverage(
            txns, list(system_events), list(social_events), list(checkins), as_of=as_of
        )
        run_id = conn.execute(
            "INSERT INTO analysis_runs (as_of, ran_at, data_start, data_end, txn_count,"
            " finding_count) VALUES (?, ?, ?, ?, ?, ?)",
            (
                as_of.isoformat(),
                stamp,
                min(c.data_start for c in sources).isoformat() if sources else None,
                max(c.data_end for c in sources).isoformat() if sources else None,
                sum(1 for t in txns if t.day <= as_of),
                len(findings),
            ),
        ).lastrowid
        conn.executemany(
            "INSERT INTO analysis_run_sources (run_id, source, data_start, data_end,"
            " event_count, as_of) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    run_id,
                    c.name,
                    c.data_start.isoformat(),
                    c.data_end.isoformat(),
                    c.count,
                    c.as_of.isoformat(),
                )
                for c in sources
            ],
        )

        for finding in findings:
            payload = _payload(finding)
            refs = _evidence_refs(finding, by_event_id)
            row = conn.execute(
                "SELECT id, payload, currency, period_start, period_end FROM insights"
                " WHERE fingerprint = ?",
                (finding.fingerprint,),
            ).fetchone()
            if row is None:
                insight_id = conn.execute(
                    "INSERT INTO insights (fingerprint, type, currency, period_start, period_end,"
                    " payload, first_seen, last_seen, updated_at, last_run_id, account)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        finding.fingerprint,
                        finding.type,
                        finding.currency,
                        finding.period.start.isoformat(),
                        finding.period.end.isoformat(),
                        payload,
                        stamp,
                        stamp,
                        stamp,
                        run_id,
                        finding.account,
                    ),
                ).lastrowid
                _write_evidence(conn, insight_id, refs)
                counts["new"] += 1
                continue

            insight_id = row["id"]
            old_refs = [
                (r["source"], r["account"], r["dedup_key"])
                for r in conn.execute(
                    "SELECT source, account, dedup_key FROM insight_evidence"
                    " WHERE insight_id = ? ORDER BY source, account, dedup_key",
                    (insight_id,),
                )
            ]
            changed = (
                row["payload"] != payload
                or row["currency"] != finding.currency
                or row["period_start"] != finding.period.start.isoformat()
                or row["period_end"] != finding.period.end.isoformat()
                or old_refs != refs
            )
            if changed:
                conn.execute(
                    "UPDATE insights SET currency = ?, period_start = ?, period_end = ?,"
                    " payload = ?, last_seen = ?, last_run_id = ?, updated_at = ? WHERE id = ?",
                    (
                        finding.currency,
                        finding.period.start.isoformat(),
                        finding.period.end.isoformat(),
                        payload,
                        stamp,
                        run_id,
                        stamp,
                        insight_id,
                    ),
                )
                if old_refs != refs:
                    conn.execute("DELETE FROM insight_evidence WHERE insight_id = ?", (insight_id,))
                    _write_evidence(conn, insight_id, refs)
                counts["updated"] += 1
            else:
                conn.execute(
                    "UPDATE insights SET last_seen = ?, last_run_id = ? WHERE id = ?",
                    (stamp, run_id, insight_id),
                )
                counts["unchanged"] += 1

        stale = conn.execute(
            "SELECT COUNT(*) FROM insights WHERE last_run_id != ?", (run_id,)
        ).fetchone()[0]
    return SaveResult(run_id=run_id, stale=stale, **counts)


def _write_evidence(
    conn: sqlite3.Connection, insight_id: int, refs: list[tuple[str, str, str]]
) -> None:
    conn.executemany(
        "INSERT INTO insight_evidence (insight_id, source, account, dedup_key)"
        " VALUES (?, ?, ?, ?)",
        [(insight_id, source, account, key) for source, account, key in refs],
    )


def latest_run(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM analysis_runs ORDER BY id DESC LIMIT 1").fetchone()


def run_sources(conn: sqlite3.Connection, run_id: int) -> list[sqlite3.Row]:
    """Per source label: data range, event count and effective as-of of one run."""
    return conn.execute(
        "SELECT * FROM analysis_run_sources WHERE run_id = ? ORDER BY source", (run_id,)
    ).fetchall()


def list_insights(
    conn: sqlite3.Connection,
    *,
    statuses: Collection[str] | None = None,
    types: Collection[str] | None = None,
    include_stale: bool = False,
    view: str = "combined",
) -> list[Insight]:
    """Insights ordered by period, type, fingerprint (deterministic).

    By default only those produced by the latest run ("current"). `view`: "combined" (all
    accounts together, the default), "accounts" (per-account insights only) or "all".
    """
    if view not in VIEWS:
        raise ValueError(f"unknown view {view!r}")
    run = latest_run(conn)
    latest_id = run["id"] if run else None
    clauses, params = [], []
    if not include_stale:
        clauses.append("i.last_run_id IS ?")
        params.append(latest_id)
    if statuses is not None:
        clauses.append(f"i.status IN ({', '.join('?' * len(statuses))})")
        params.extend(statuses)
    if types is not None:
        clauses.append(f"i.type IN ({', '.join('?' * len(types))})")
        params.extend(types)
    if view == "combined":
        clauses.append("i.account IS NULL")
    elif view == "accounts":
        clauses.append("i.account IS NOT NULL")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"SELECT i.* FROM insights i {where}"
        " ORDER BY i.period_start, i.type, i.account, i.fingerprint",
        params,
    ).fetchall()
    return [_to_insight(conn, row, latest_id) for row in rows]


def _to_insight(conn: sqlite3.Connection, row: sqlite3.Row, latest_id: int | None) -> Insight:
    payload = json.loads(row["payload"])
    evidence = tuple(
        (r["source"], r["dedup_key"])
        for r in conn.execute(
            "SELECT source, dedup_key FROM insight_evidence WHERE insight_id = ?"
            " ORDER BY source, dedup_key",
            (row["id"],),
        )
    )
    return Insight(
        fingerprint=row["fingerprint"],
        type=row["type"],
        status=row["status"],
        note=row["note"],
        currency=row["currency"],
        period_start=date.fromisoformat(row["period_start"]),
        period_end=date.fromisoformat(row["period_end"]),
        numbers=payload["numbers"],
        summary=payload["summary"],
        assumptions=tuple(payload["assumptions"]),
        evidence=evidence,
        first_seen=row["first_seen"],
        last_seen=row["last_seen"],
        updated_at=row["updated_at"],
        current=row["last_run_id"] == latest_id,
        account=row["account"],
    )


def find_insight(conn: sqlite3.Connection, prefix: str) -> Insight:
    """Look up by fingerprint prefix (like git). Must be unique and >= 6 characters."""
    prefix = prefix.strip().lower()
    if len(prefix) < MIN_PREFIX:
        raise InsightError(f"Insight id must be at least {MIN_PREFIX} characters: {prefix!r}")
    rows = conn.execute(
        "SELECT * FROM insights WHERE fingerprint LIKE ? ESCAPE '\\' ORDER BY fingerprint",
        (prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%",),
    ).fetchall()
    if not rows:
        raise InsightError(f"No insight matches {prefix!r}")
    if len(rows) > 1:
        options = ", ".join(r["fingerprint"][: SHORT_ID_LENGTH + 2] for r in rows[:5])
        raise InsightError(
            f"{prefix!r} matches {len(rows)} insights ({options}); use more characters"
        )
    run = latest_run(conn)
    return _to_insight(conn, rows[0], run["id"] if run else None)


def set_status(
    conn: sqlite3.Connection,
    prefix: str,
    status: str,
    note: str | None = None,
    *,
    now: datetime,
) -> Insight:
    """Change an insight's status (and optionally its note; None keeps the old note)."""
    if status not in STATUSES:
        raise InsightError(f"Unknown status {status!r}; expected one of {', '.join(STATUSES)}")
    insight = find_insight(conn, prefix)
    new_note = insight.note if note is None else note
    if status != insight.status or new_note != insight.note:
        with conn:
            conn.execute(
                "UPDATE insights SET status = ?, note = ?, updated_at = ? WHERE fingerprint = ?",
                (status, new_note, _timestamp(now), insight.fingerprint),
            )
    return find_insight(conn, insight.fingerprint)


# --- review export / import (statuses survive deleting and rebuilding the database) ---

REVIEW_FORMAT = 2  # 2 adds the check-ins section; 1 files still import
READABLE_FORMATS = (1, 2)
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class ReviewImport:
    applied: int  # status or note changed
    unchanged: int
    unknown: int  # fingerprints not in this database (run `ayin analyze` first)
    checkins_applied: int = 0  # check-ins added or changed
    checkins_unchanged: int = 0
    has_checkins: bool = False  # the file carried a check-ins section


def export_reviews(conn: sqlite3.Connection) -> dict:
    """Status and note of every reviewed insight (accepted, dismissed, or with a note).

    Includes insights from older runs: keeping their decisions is the point.
    Insights that are 'new' with no note carry no decision and are left out.
    """
    rows = conn.execute(
        "SELECT fingerprint, status, note FROM insights"
        " WHERE status != 'new' OR note IS NOT NULL ORDER BY fingerprint"
    ).fetchall()
    checkins = conn.execute("SELECT date, mood, energy FROM checkins ORDER BY date").fetchall()
    return {
        "format": REVIEW_FORMAT,
        "fingerprint_version": FINGERPRINT_VERSION,
        "insights": {r["fingerprint"]: {"status": r["status"], "note": r["note"]} for r in rows},
        # Private values: the CLI refuses to write this file inside the source repo.
        "checkins": {r["date"]: {"mood": r["mood"], "energy": r["energy"]} for r in checkins},
    }


def import_reviews(conn: sqlite3.Connection, data: object, *, now: datetime) -> ReviewImport:
    """Apply an export. The file wins over what the database holds.

    The whole file is validated first and applied in one transaction, so a bad
    file changes nothing. Messages never quote values from the file.
    """
    entries = _validated_reviews(data)
    checkins = _validated_checkins(data)
    stamp = _timestamp(now)
    applied = unchanged = unknown = 0
    checkins_applied = checkins_unchanged = 0
    with conn:
        for day, (mood, energy) in checkins.items():
            row = conn.execute(
                "SELECT mood, energy FROM checkins WHERE date = ?", (day,)
            ).fetchone()
            if row is not None and (row["mood"], row["energy"]) == (mood, energy):
                checkins_unchanged += 1
                continue
            conn.execute(
                "INSERT INTO checkins (date, mood, energy, created_at) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(date) DO UPDATE SET mood = excluded.mood, energy = excluded.energy",
                (day, mood, energy, stamp),
            )
            checkins_applied += 1
        for fingerprint, (status, note) in entries.items():
            row = conn.execute(
                "SELECT status, note FROM insights WHERE fingerprint = ?", (fingerprint,)
            ).fetchone()
            if row is None:
                unknown += 1
            elif (row["status"], row["note"]) == (status, note):
                unchanged += 1
            else:
                conn.execute(
                    "UPDATE insights SET status = ?, note = ?, updated_at = ?"
                    " WHERE fingerprint = ?",
                    (status, note, stamp, fingerprint),
                )
                applied += 1
    return ReviewImport(
        applied=applied,
        unchanged=unchanged,
        unknown=unknown,
        checkins_applied=checkins_applied,
        checkins_unchanged=checkins_unchanged,
        has_checkins=bool(checkins),
    )


def _validated_reviews(data: object) -> dict[str, tuple[str, str | None]]:
    if not isinstance(data, dict) or not isinstance(data.get("insights"), dict):
        raise InsightError("Not an Ayin review export (expected an object with 'insights').")
    if data.get("format") not in READABLE_FORMATS:
        raise InsightError(
            f"Unsupported review export format (this version reads {REVIEW_FORMAT} and older)."
        )
    if data.get("fingerprint_version") != FINGERPRINT_VERSION:
        raise InsightError(
            "This export was made with a different fingerprint version "
            f"(this version uses {FINGERPRINT_VERSION}); its ids would not match."
        )
    entries = {}
    for fingerprint, entry in data["insights"].items():
        label = f"entry {str(fingerprint)[:SHORT_ID_LENGTH]!r}"
        if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            raise InsightError(f"{label}: the key is not a fingerprint")
        if not isinstance(entry, dict) or set(entry) - {"status", "note"}:
            raise InsightError(f"{label}: expected only 'status' and 'note'")
        status, note = entry.get("status"), entry.get("note")
        if status not in STATUSES:
            raise InsightError(f"{label}: status must be one of {', '.join(STATUSES)}")
        if note is not None and not isinstance(note, str):
            raise InsightError(f"{label}: note must be text or null")
        entries[fingerprint] = (status, note)
    return entries


def _validated_checkins(data: dict) -> dict[str, tuple[int, int]]:
    """The check-ins of an export, checked whole before anything is written.

    Messages name the entry's position only, never a date's mood or energy.
    """
    section = data.get("checkins")
    if section is None:
        return {}
    if data.get("format") != REVIEW_FORMAT or not isinstance(section, dict):
        raise InsightError("The check-ins section is not valid for this export format.")
    entries = {}
    for position, (day, entry) in enumerate(sorted(section.items(), key=lambda kv: str(kv[0])), 1):
        label = f"check-in entry {position}"
        if not isinstance(day, str) or not _DATE.fullmatch(day):
            raise InsightError(f"{label}: the key is not a date (YYYY-MM-DD)")
        try:
            date.fromisoformat(day)
        except ValueError:
            raise InsightError(f"{label}: the key is not a real date") from None
        if not isinstance(entry, dict) or set(entry) != {"mood", "energy"}:
            raise InsightError(f"{label}: expected exactly 'mood' and 'energy'")
        mood, energy = entry["mood"], entry["energy"]
        if not (valid_score(mood) and valid_score(energy)):
            raise InsightError(f"{label}: mood and energy must be whole numbers from 1 to 5")
        entries[day] = (mood, energy)
    return entries

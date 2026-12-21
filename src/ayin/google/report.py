"""What the Google import and `google stats` print: counts, days and hours. No value, ever."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field

from ayin.google import SOURCE, importer, rules
from ayin.google.importer import GoogleResult


def _n(number: int) -> str:
    return f"{number:,}"


def _pairs(counter: dict) -> str:
    return ", ".join(f"{name} {_n(count)}" for name, count in sorted(counter.items())) or "none"


def render_result(result: GoogleResult, local_offset: str) -> list[str]:
    stats = result.read
    head = "Dry run, nothing was written: " if result.dry_run else ""
    lines = [
        f"{head}google export (times shown as local {local_offset}):",
        f"  files read: {_pairs(stats.files_read)}; folders not opened (Maps, Gmail, Photos, "
        f"Assistant): {_n(stats.files_not_opened)}",
        f"  records: {_n(result.records)} read ({_pairs(result.formats)})"
        + (f", {_n(result.bad_records)} bad" if result.bad_records else ""),
    ]
    label = "would be stored" if result.dry_run else "stored"
    lines.append(f"  new events ({label}): {_pairs(result.stored)}")
    if sum(result.duplicates.values()):
        lines.append(f"  already known (same key): {_pairs(result.duplicates)}")
    if sum(result.fallback.values()):
        lines.append(
            f"  same event in the other format (within {importer.FALLBACK_SECONDS} s, "
            f"not stored again): {_pairs(result.fallback)}"
        )
    if result.skipped:
        by_reason: dict[str, Counter] = {}
        for (reason, product), count in result.skipped.items():
            by_reason.setdefault(reason, Counter())[product] += count
        for reason in (*rules.REASONS, *sorted(set(by_reason) - set(rules.REASONS))):
            if reason in by_reason:
                lines.append(f"  left out, {reason}: {_pairs(by_reason[reason])}")
    left: Counter = Counter()
    for (_, product), count in result.skipped.items():
        left[product] += count
    names = sorted(set(result.kept) | set(left))
    if names:
        lines.append("  by product (kept / left out):")
        lines += [
            f"    {name}: {_n(result.kept.get(name, 0))} / {_n(left.get(name, 0))}"
            for name in names
        ]
    for problem in (
        (stats.files_unreadable, "files could not be read"),
        (stats.files_too_large, "files too large"),
        (stats.files_encrypted, "encrypted files"),
        (stats.no_record_found, "HTML files with no repeating record found"),
    ):
        if problem[0]:
            lines.append(f"  {_n(problem[0])} {problem[1]}")
    if result.account:
        lines.append(f"  account: {result.account}")
    lines += [f"  {note}" for note in result.notes]
    lines += [f"  warning: {warning}" for warning in result.warnings]
    if result.overlap_other:
        lines.append(
            f"  {_n(result.overlap_other)} events already exist under another Google account"
        )
    if result.chrome_total:
        lines.append(
            f"  Chrome: {_n(result.chrome_total)} visits, {_n(result.chrome_seen_in_activity)} "
            'also "Visited" in My Activity (same link, within 2 minutes)'
        )
    return lines


@dataclass
class TypeStats:
    type: str
    events: int
    first_day: str
    last_day: str
    active_days: int
    hours: list[int] | None  # None: only the day is trusted


@dataclass
class AccountStats:
    label: str
    events: int = 0
    types: list[TypeStats] = field(default_factory=list)
    last_import: dict | None = None
    chrome: tuple[int, int] | None = None


def collect(conn: sqlite3.Connection) -> list[AccountStats]:
    found = []
    for account in conn.execute(
        "SELECT a.id, a.label FROM accounts a WHERE a.platform = 'google' ORDER BY a.id"
    ).fetchall():
        item = AccountStats(account["label"])
        for row in conn.execute(
            "SELECT type, ts_precision, COUNT(*) AS n, MIN(substr(ts, 1, 10)) AS first,"
            " MAX(substr(ts, 1, 10)) AS last, COUNT(DISTINCT substr(ts, 1, 10)) AS days"
            " FROM events WHERE source = ? AND account_id = ? GROUP BY type, ts_precision"
            " ORDER BY type",
            (SOURCE, account["id"]),
        ):
            hours = None
            if row["ts_precision"] == "second":
                hours = [0] * 24
                for h in conn.execute(
                    "SELECT CAST(substr(ts, 12, 2) AS INTEGER) AS hour, COUNT(*) AS n FROM events"
                    " WHERE source = ? AND account_id = ? AND type = ? GROUP BY hour",
                    (SOURCE, account["id"], row["type"]),
                ):
                    hours[h["hour"]] = h["n"]
            item.events += row["n"]
            item.types.append(
                TypeStats(row["type"], row["n"], row["first"], row["last"], row["days"], hours)
            )
        meta = conn.execute(
            "SELECT value FROM app_meta WHERE name = ?", (importer.META_PREFIX + account["label"],)
        ).fetchone()
        if meta:
            item.last_import = json.loads(meta["value"])
        if any(t.type == rules.CHROME_VISIT for t in item.types):
            item.chrome = importer.chrome_overlap(conn, account["id"])
        found.append(item)
    return found


def render_stats(items: list[AccountStats]) -> list[str]:
    if not items:
        return ["No Google accounts yet."]
    lines: list[str] = []
    for item in items:
        lines += ["", f"ACCOUNT  {item.label}  {_n(item.events)} events"]
        if not item.types:
            lines.append("  no events")
        for stat in item.types:
            lines.append(
                f"  {stat.type}  {_n(stat.events)} events  {stat.first_day} to {stat.last_day}  "
                f"{_n(stat.active_days)} active days"
            )
            if stat.hours is None:
                lines.append("    day level only: the hour of these events is not trusted")
            else:
                for start in range(0, 24, 6):
                    counts = "  ".join(_n(c) for c in stat.hours[start : start + 6])
                    lines.append(f"    HOUR {start:02d}-{start + 5:02d}  {counts}")
        if item.chrome:
            lines.append(
                f"  Chrome visits also seen as visits in My Activity: {_n(item.chrome[1])} of "
                f"{_n(item.chrome[0])}"
            )
        if item.last_import:
            lines += _last_import(item.last_import)
    return lines or [""]


def _last_import(data: dict) -> list[str]:
    lines = [
        f"  LAST IMPORT  {_n(data['records'])} records, {_n(data['bad_records'])} bad",
        f"    new: {_pairs(data['stored'])}",
        f"    already known: {_pairs(data['duplicates'])}; "
        f"other format: {_pairs(data['fallback'])}",
    ]
    left: dict[str, Counter] = {}
    for key, count in data["skipped"].items():
        reason, product = key.split("|", 1)
        left.setdefault(reason, Counter())[product] += count
    for reason in sorted(left):
        lines.append(f"    left out, {reason}: {_pairs(left[reason])}")
    if data.get("pairs"):
        lines.append(
            f"    HTML against JSON: {_n(data['pairs'])} pairs, median difference "
            f"{data['median_difference']:g} s"
        )
    return lines

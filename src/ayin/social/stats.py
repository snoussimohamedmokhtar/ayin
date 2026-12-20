"""Counts-only summary of the social events in the database. Never prints any value."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime

from ayin.social import SOURCE


@dataclass
class StreamStats:
    platform: str
    stream: str
    records: int
    first_day: date
    last_day: date
    active_days: int
    hours: list[int] = field(default_factory=lambda: [0] * 24)  # by local hour
    sent: int | None = None
    received: int | None = None
    unknown: int | None = None

    @property
    def span_days(self) -> int:
        return (self.last_day - self.first_day).days + 1


def from_moments(
    platform: str,
    stream: str,
    local_moments: list[datetime],
    sent: int | None = None,
    received: int | None = None,
    unknown: int | None = None,
) -> StreamStats | None:
    """The same summary as `collect`, from records held in memory (used by --dry-run)."""
    if not local_moments:
        return None
    days = {m.date() for m in local_moments}
    entry = StreamStats(
        platform,
        stream,
        len(local_moments),
        min(days),
        max(days),
        len(days),
        sent=sent,
        received=received,
        unknown=unknown,
    )
    for moment in local_moments:
        entry.hours[moment.hour] += 1
    return entry


def collect(conn: sqlite3.Connection, platform: str | None = None) -> list[StreamStats]:
    where, params = "source = ?", [SOURCE]
    if platform:
        where += " AND json_extract(metadata, '$.platform') = ?"
        params.append(platform)
    rows = conn.execute(
        f"""
        SELECT json_extract(metadata, '$.platform') AS platform,
               json_extract(metadata, '$.stream') AS stream,
               COUNT(*) AS records,
               MIN(substr(ts, 1, 10)) AS first_day,
               MAX(substr(ts, 1, 10)) AS last_day,
               COUNT(DISTINCT substr(ts, 1, 10)) AS active_days
        FROM events WHERE {where}
        GROUP BY platform, stream ORDER BY platform, stream
        """,
        params,
    ).fetchall()
    stats = []
    for row in rows:
        entry = StreamStats(
            row["platform"],
            row["stream"],
            row["records"],
            date.fromisoformat(row["first_day"]),
            date.fromisoformat(row["last_day"]),
            row["active_days"],
        )
        key = [SOURCE, row["platform"], row["stream"]]
        for hour, n in conn.execute(
            """
            SELECT CAST(substr(ts, 12, 2) AS INTEGER), COUNT(*) FROM events
            WHERE source = ? AND json_extract(metadata, '$.platform') = ?
              AND json_extract(metadata, '$.stream') = ?
            GROUP BY 1
            """,
            key,
        ):
            entry.hours[hour] = n
        directions = dict(
            conn.execute(
                """
                SELECT json_extract(metadata, '$.direction'), COUNT(*) FROM events
                WHERE source = ? AND json_extract(metadata, '$.platform') = ?
                  AND json_extract(metadata, '$.stream') = ?
                  AND json_extract(metadata, '$.direction') IS NOT NULL
                GROUP BY 1
                """,
                key,
            ).fetchall()
        )
        if directions:
            entry.sent = directions.get("sent", 0)
            entry.received = directions.get("received", 0)
            entry.unknown = directions.get("unknown", 0)
        stats.append(entry)
    return stats


def render(stats: list[StreamStats], order: list[str] | None = None) -> str:
    if not stats:
        return "No social events yet. Run `ayin social import FILE` first."
    if order:
        rank = {name: i for i, name in enumerate(order)}
        stats = sorted(stats, key=lambda s: (s.platform, rank.get(s.stream, len(rank)), s.stream))
    many = len({s.platform for s in stats}) > 1
    lines = []
    for s in stats:
        label = f"{s.platform}/{s.stream}" if many else s.stream
        lines.append(
            f"{label}: {s.records:,} records over {s.span_days:,} days, "
            f"{s.active_days:,} active days"
        )
        if s.sent is not None:
            lines.append(f"  sent {s.sent:,}, received {s.received:,}, unknown {s.unknown or 0:,}")
        for start in (0, 12):
            cells = " ".join(f"{n:>6,}" for n in s.hours[start : start + 12])
            lines.append(f"  hours {start:02d}-{start + 11:02d} {cells}")
    lines.append("Hours are local time.")
    return "\n".join(lines)


GAP_QUANTILES = (10, 50, 90, 99)
SESSION_GAPS_MINUTES = (5, 10, 30)


def _nearest_rank(sorted_values: list[int], percent: int) -> int:
    rank = max(1, -(-percent * len(sorted_values) // 100))  # ceil, at least 1
    return sorted_values[rank - 1]


def collect_gaps(conn: sqlite3.Connection, stream: str, platform: str | None = None) -> dict:
    """Gaps between consecutive records of one stream, and sessions for several gap limits.

    Numbers only: seconds between records, session counts, and estimated session minutes
    (last record minus first record, plus one minute).
    """
    where, params = "source = ? AND json_extract(metadata, '$.stream') = ?", [SOURCE, stream]
    if platform:
        where += " AND json_extract(metadata, '$.platform') = ?"
        params.append(platform)
    moments = sorted(
        int(datetime.fromisoformat(row[0]).timestamp())
        for row in conn.execute(f"SELECT ts_utc FROM events WHERE {where}", params)
    )
    gaps = sorted(b - a for a, b in zip(moments, moments[1:], strict=False))
    result: dict = {"stream": stream, "records": len(moments), "gaps": len(gaps)}
    if gaps:
        result["quantiles_seconds"] = {f"p{q}": _nearest_rank(gaps, q) for q in GAP_QUANTILES}
        result["zero_gaps"] = sum(1 for g in gaps if g == 0)
    sessions = {}
    for limit in SESSION_GAPS_MINUTES:
        minutes: list[int] = []
        if moments:
            start = previous = moments[0]
            for moment in moments[1:]:
                if moment - previous > limit * 60:
                    minutes.append((previous - start) // 60 + 1)
                    start = moment
                previous = moment
            minutes.append((previous - start) // 60 + 1)
        minutes.sort()
        sessions[limit] = (
            {
                "sessions": len(minutes),
                "median": _nearest_rank(minutes, 50),
                "p90": _nearest_rank(minutes, 90),
                "max": minutes[-1],
            }
            if minutes
            else {"sessions": 0}
        )
    result["sessions"] = sessions
    return result


def render_gaps(result: dict) -> str:
    stream = result["stream"]
    if not result["records"]:
        return f"No {stream} records yet."
    lines = [f"{stream}: {result['records']:,} records, {result['gaps']:,} gaps between them"]
    if result["gaps"]:
        q = result["quantiles_seconds"]
        lines.append(
            "  gap between consecutive records, seconds: "
            + ", ".join(f"{name} {value:,}" for name, value in q.items())
            + f" ({result['zero_gaps']:,} gaps of 0 s)"
        )
    for limit, entry in result["sessions"].items():
        lines.append(
            f"  gap limit {limit} min: {entry['sessions']:,} sessions, estimated minutes "
            f"median {entry['median']:,}, p90 {entry['p90']:,}, max {entry['max']:,}"
        )
    lines.append("Estimated minutes = last record - first record + 1. Times are not shown.")
    return "\n".join(lines)

"""Import a social-media export (JSON, or a ZIP holding one JSON file) into `events`.

Privacy rules, enforced here and not just by convention:
- Only fields named in the mapping are read from a record (Stream.fields is the allow-list),
  and sections named in `exclude` are never searched.
- Links, user names, sources and conversation / live-room keys are replaced by a keyed hash.
  The raw value is never stored. Message, comment and search text is never read.
- Short category fields ("enum") are accepted only if they have few distinct values.
- Errors say which stream, record number and field were wrong, never what the value was.

The import is one transaction: any failure leaves the database as it was. Re-importing is
safe and idempotent: the dedup key uses the raw time string from the file, so a changed zone
setting UPDATES the stored times of existing rows instead of adding or skipping them.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from ayin.jsonfile import DEFAULT_MAX_ENTRIES, DEFAULT_MAX_MB, JsonFileError, load_single_json
from ayin.social import calibrate
from ayin.social.mapping import SocialMapping, Stream, parse_offset
from ayin.social.secret import Hasher, SecretError, open_hasher
from ayin.social.select import SelectorError, find_chain, select

SOURCE = "social"
PARSER_VERSION = "1"
MAX_ENUM_VALUE_LENGTH = 40

_TIME = re.compile(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})( UTC)?\Z")
_ENUM_VALUE = re.compile(rf"[\w .:/-]{{1,{MAX_ENUM_VALUE_LENGTH}}}\Z")


class SocialImportError(Exception):
    """The whole import is refused. Messages never contain file content."""


@dataclass
class RecordError:
    index: int  # 1-based position within the stream
    message: str


@dataclass
class StreamResult:
    name: str
    found: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    copies: int = 1
    errors: list[RecordError] = field(default_factory=list)


@dataclass
class ImportResult:
    streams: list[StreamResult] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class _Raw:
    """A record reduced to the mapped fields. Raw ids are hashed before anything is stored."""

    index: int
    time_text: str
    moment_utc: datetime
    content: dict[str, str] = field(default_factory=dict)  # hash kind -> raw value
    group_key: str | None = None
    direction: str | None = None
    value: int | None = None
    enums: dict[str, str] = field(default_factory=dict)
    epoch: float | None = None  # only read for calibration; never stored


class _Problem(Exception):
    pass


def normalize_name(text: str) -> str:
    """The comparison form of a user name: NFKC, casefolded, trimmed."""
    return unicodedata.normalize("NFKC", text).casefold().strip()


def parse_time(text: str, mapping: SocialMapping) -> datetime:
    """A time string from the export as an aware UTC datetime."""
    match = _TIME.match(text)
    if not match:
        raise _Problem("not a recognised time")
    naive = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S")
    zone = UTC if match.group(2) else mapping.assume_tz
    return naive.replace(tzinfo=zone).astimezone(UTC)


def _text_field(record: dict, name: str) -> str:
    value = record.get(name)
    if value is None:
        raise _Problem(f"field '{name}': missing")
    if not isinstance(value, str) or not value:
        raise _Problem(f"field '{name}': must be text")
    return value


def _records(stream: Stream, node: object) -> list[tuple[str | None, object]]:
    """(group key, record) pairs for the selected node."""
    shape = stream.select.shape
    if shape == "list":
        return [(None, item) for item in node]  # type: ignore[union-attr]
    pairs: list[tuple[str | None, object]] = []
    for key, value in node.items():  # type: ignore[union-attr]
        if shape == "map_of_lists":
            pairs.extend((key, item) for item in value)
        elif stream.each:
            inner = value.get(stream.each) if isinstance(value, dict) else None
            if isinstance(inner, list):
                pairs.extend((key, item) for item in inner)
        else:
            pairs.append((key, value))
    return pairs


def _extract(
    stream: Stream, node: object, mapping: SocialMapping, username: str | None
) -> tuple[list[_Raw], list[RecordError]]:
    raws: list[_Raw] = []
    errors: list[RecordError] = []
    for index, (group, record) in enumerate(_records(stream, node), start=1):
        try:
            if not isinstance(record, dict):
                raise _Problem("record: not an object")
            time_text = _text_field(record, stream.time_field)
            try:
                moment = parse_time(time_text, mapping)
            except _Problem:
                raise _Problem(f"field '{stream.time_field}': not a recognised time") from None
            raw = _Raw(index, time_text, moment, group_key=group)
            for kind, name in stream.hashes:
                raw.content[kind] = _text_field(record, name)
            if stream.direction_field:
                sender = _text_field(record, stream.direction_field)
                same = normalize_name(sender) == username
                raw.direction = "sent" if same else "received"
            if stream.value_field:
                value = record.get(stream.value_field)
                if isinstance(value, bool) or not isinstance(value, int):
                    raise _Problem(f"field '{stream.value_field}': must be a whole number")
                raw.value = value
            if stream.calibrate_field:
                epoch = record.get(stream.calibrate_field)
                if isinstance(epoch, int | float) and not isinstance(epoch, bool):
                    # milliseconds look like >1e11 seconds
                    raw.epoch = epoch / 1000 if epoch > 1e11 else float(epoch)
            for name, _limit in stream.enums:
                value = record.get(name)
                if value is None:
                    continue
                if not isinstance(value, str):
                    raise _Problem(f"field '{name}': must be text")
                raw.enums[name] = value
        except _Problem as problem:
            errors.append(RecordError(index, str(problem)))
            continue
        raws.append(raw)
    return raws, errors


def _check_enums(stream: Stream, raws: list[_Raw]) -> None:
    """Refuse the whole import if an enum field could be carrying free text."""
    for name, limit in stream.enums:
        values = {r.enums[name] for r in raws if name in r.enums}
        if len(values) > limit:
            raise SocialImportError(
                f"stream '{stream.name}': field '{name}' has {len(values):,} distinct values "
                f"(the mapping allows {limit}); it may hold free text, so nothing was imported"
            )
        if not all(_ENUM_VALUE.match(v) for v in values):
            raise SocialImportError(
                f"stream '{stream.name}': field '{name}' has values that do not look like "
                "short category names; nothing was imported"
            )


def _username(root: object, mapping: SocialMapping) -> tuple[str | None, str | None]:
    """(normalised profile user name, why it was not found), kept in memory only.

    The name is looked up by its ancestor chain (Profile Info > ProfileMap > userName) at any
    depth, because exports wrap their sections in layers of varying depth. The reason names
    the missing step and never contains a value.
    """
    chain = mapping.username_path
    found = find_chain(root, chain, mapping.exclude)
    if not found.values:
        if found.reached == 0:
            return None, f"no '{chain[0]}' section in the export"
        return None, f"no '{chain[found.reached]}' found under '{chain[found.reached - 1]}'"
    names = {normalize_name(v) for v in found.values if isinstance(v, str) and normalize_name(v)}
    if not names:
        return None, f"the '{chain[-1]}' value is empty"
    if len(names) > 1:
        raise SocialImportError(
            f"the profile user name is ambiguous: {len(names)} different '{chain[-1]}' values "
            f"under '{chain[-2] if len(chain) > 1 else chain[0]}'; nothing was imported"
        )
    return names.pop(), None


def _identity(stream: Stream, raw: _Raw, hasher: Hasher) -> tuple[str, dict[str, str]]:
    """(the identity part of the dedup key, the hashes to store)."""
    hashes = {kind: hasher.digest(kind, value) for kind, value in raw.content.items()}
    if stream.group_hash and raw.group_key is not None:
        hashes[stream.group_hash] = hasher.digest(stream.group_hash, raw.group_key)
    parts = [hashes[k] for k in sorted(hashes)]
    if raw.direction:
        parts.append(raw.direction)
    return ":".join(parts), hashes


def _event_type(stream: Stream, raw: _Raw) -> str:
    if stream.type is not None:
        return stream.type
    return (stream.type_sent if raw.direction == "sent" else stream.type_received) or ""


def _batch_id(conn: sqlite3.Connection, platform: str, name: str, digest: str, rows: int) -> int:
    profile = f"{SOURCE}:{platform}"
    row = conn.execute(
        "SELECT id FROM import_batches WHERE file_hash = ? AND profile = ?", (digest, profile)
    ).fetchone()
    if row:
        return row["id"]
    return conn.execute(
        "INSERT INTO import_batches (source, profile, parser_version, file_path, file_hash,"
        " row_count) VALUES (?, ?, ?, ?, ?, ?)",
        (SOURCE, profile, PARSER_VERSION, name, digest, rows),
    ).lastrowid


def _upsert_stream(
    conn: sqlite3.Connection,
    mapping: SocialMapping,
    stream: Stream,
    raws: list[_Raw],
    hasher: Hasher,
    local_offset: str,
    batch_id: int,
    file_name: str,
    result: StreamResult,
) -> None:
    local_tz = parse_offset(local_offset)
    prefix = f"{mapping.platform}|{stream.name}|"
    existing = {
        row["dedup_key"]: (row["ts"], row["tz_offset"], row["ts_utc"])
        for row in conn.execute(
            "SELECT dedup_key, ts, tz_offset, ts_utc FROM events"
            " WHERE source = ? AND substr(dedup_key, 1, ?) = ?",
            (SOURCE, len(prefix), prefix),
        )
    }
    seen: Counter[tuple[str, str]] = Counter()
    inserts: list[tuple] = []
    updates: list[tuple] = []
    for raw in raws:
        identity, hashes = _identity(stream, raw, hasher)
        seen[(raw.time_text, identity)] += 1
        key = f"{prefix}{raw.time_text}|{identity}|{seen[(raw.time_text, identity)]}"
        local = raw.moment_utc.astimezone(local_tz)
        times = (
            local.replace(tzinfo=None).isoformat(timespec="seconds"),
            local_offset,
            raw.moment_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        if key in existing:
            if existing[key] == times:
                result.unchanged += 1
            else:
                updates.append((*times, batch_id, SOURCE, key))
                result.updated += 1
            continue
        existing[key] = times
        metadata = {"platform": mapping.platform, "stream": stream.name, **hashes}
        if raw.direction:
            metadata["direction"] = raw.direction
        if raw.enums:
            metadata["enum"] = dict(sorted(raw.enums.items()))
        inserts.append(
            (
                *times,
                SOURCE,
                _event_type(stream, raw),
                raw.value,
                stream.value_unit if raw.value is not None else None,
                json.dumps(metadata, sort_keys=True),
                key,
                file_name,
                raw.index,
                batch_id,
            )
        )
        result.inserted += 1
    conn.executemany(
        """
        INSERT INTO events (ts, tz_offset, ts_utc, ts_precision, source, type, value, unit,
                            metadata, dedup_key, source_file, source_line, import_batch_id)
        VALUES (?, ?, ?, 'second', ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        inserts,
    )
    conn.executemany(
        "UPDATE events SET ts = ?, tz_offset = ?, ts_utc = ?, import_batch_id = ?"
        " WHERE source = ? AND dedup_key = ?",
        updates,
    )


def import_social(
    conn: sqlite3.Connection,
    path: Path,
    mapping: SocialMapping,
    local_offset: str,
    max_mb: float = DEFAULT_MAX_MB,
    max_entries: int = DEFAULT_MAX_ENTRIES,
    username_override: str | None = None,
) -> ImportResult:
    """Import one export atomically. Raises SocialImportError (nothing is changed)."""
    try:
        root, data = load_single_json(path, max_mb, max_entries)
    except JsonFileError as exc:
        raise SocialImportError(str(exc)) from None
    result = ImportResult()
    username = None
    if any(s.direction_field for s in mapping.streams):
        username, reason = _username(root, mapping)
        if username is None:
            fallback = normalize_name(username_override) if username_override else ""
            if not fallback:
                raise SocialImportError(
                    f"the profile user name could not be found: {reason}. Sent and received "
                    "messages cannot be told apart, so nothing was imported. You can set "
                    "username in settings.toml for exports without a profile name."
                )
            username = fallback
            result.notes.append(
                f"profile user name not found in the export ({reason}); "
                "using the username from settings.toml"
            )

    extracted: list[tuple[Stream, list[_Raw], StreamResult]] = []
    for stream in mapping.streams:
        try:
            selection = select(root, stream.select, stream.name, mapping.exclude)
        except SelectorError as exc:
            raise SocialImportError(str(exc)) from None
        raws, errors = _extract(stream, selection.node, mapping, username)
        _check_enums(stream, raws)
        stream_result = StreamResult(
            stream.name, found=len(raws) + len(errors), copies=selection.copies, errors=errors
        )
        if selection.copies > 1:
            result.notes.append(
                f"stream '{stream.name}': {selection.copies} identical copies of the list "
                "found, used 1"
            )
        extracted.append((stream, raws, stream_result))
        result.streams.append(stream_result)

    try:
        with conn:
            hasher = open_hasher(conn)
            batch = _batch_id(
                conn,
                mapping.platform,
                path.name,
                hashlib.sha256(data).hexdigest(),
                sum(len(raws) for _, raws, _ in extracted),
            )
            for stream, raws, stream_result in extracted:
                _upsert_stream(
                    conn,
                    mapping,
                    stream,
                    raws,
                    hasher,
                    local_offset,
                    batch,
                    path.name,
                    stream_result,
                )
    except SecretError as exc:
        raise SocialImportError(str(exc)) from None
    _add_warnings(result, extracted)
    _calibrate(result, mapping, extracted)
    return result


def _add_warnings(
    result: ImportResult, extracted: list[tuple[Stream, list[_Raw], StreamResult]]
) -> None:
    for stream, raws, _ in extracted:
        if not stream.direction_field or not raws:
            continue
        sides = Counter(r.direction for r in raws)
        for side in ("sent", "received"):
            if sides[side] == 0:
                result.warnings.append(
                    f"stream '{stream.name}': no {side} messages found; "
                    "check that the profile user name matches the From field"
                )


HISTOGRAM_REFERENCE = "views"
HISTOGRAM_OTHER = "logins"


def _calibrate(
    result: ImportResult,
    mapping: SocialMapping,
    extracted: list[tuple[Stream, list[_Raw], StreamResult]],
) -> None:
    """Report (never correct) whether the mapped time zone fits the data."""
    assume_minutes = int(mapping.assume_tz.utcoffset(None).total_seconds() // 60)
    hours: dict[str, list[int]] = {}
    for stream, raws, _ in extracted:
        if stream.calibrate_field:
            diffs = [(r.moment_utc.timestamp() - r.epoch) / 60 for r in raws if r.epoch is not None]
            check = calibrate.epoch_check(diffs)
            if check:
                line, warning = calibrate.epoch_lines(stream.name, check, assume_minutes)
                result.notes.append(line)
                if warning:
                    result.warnings.append(warning)
        if stream.name in (HISTOGRAM_REFERENCE, HISTOGRAM_OTHER):
            hours[stream.name] = [r.moment_utc.hour for r in raws]
    if len(hours) == 2:
        line, warning = calibrate.histogram_lines(
            HISTOGRAM_REFERENCE,
            calibrate.hour_histogram(hours[HISTOGRAM_REFERENCE]),
            HISTOGRAM_OTHER,
            calibrate.hour_histogram(hours[HISTOGRAM_OTHER]),
        )
        result.notes.append(line)
        if warning:
            result.warnings.append(warning)

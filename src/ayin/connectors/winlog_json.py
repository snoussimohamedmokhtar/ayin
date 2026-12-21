"""Windows event-log connector: reads scripts/export_winlog.ps1 output (JSON Lines).

Line 1 is a header, every other line one record with allow-listed fields only.
Each record becomes an event with source='winlog', ts_precision='second' and
type from the event-id mapping ('other' when unmapped).

Dedup key: log + record id + UTC time. Record ids restart at 1 when a log is
cleared, so the id alone would silently drop new events as "duplicates".

Validation errors name the line and the field, never the value: the file is
the user's real data. Messages (only present with -IncludeMessage) are cleaned
again here, so the guarantee doesn't depend on the script.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ayin import accounts
from ayin.connectors.winlog_mapping import LOGS, WinlogMapping

PARSER_VERSION = "1"
PROFILE_NAME = "winlog_json"
FORMAT = "ayin-winlog"
VERSION = 1
SOURCE = "winlog"
PLATFORM = "windows"
# What the export script writes by default, and the one opt-in extra field.
DEFAULT_FIELDS = ("time", "log", "record_id", "provider", "event_id", "level", "app")
MESSAGE_FIELD = "message"
ALLOWED_FIELDS = (*DEFAULT_FIELDS, MESSAGE_FIELD)
REQUIRED_FIELDS = ("time", "log", "record_id", "provider", "event_id", "level")
MAX_MESSAGE_LENGTH = 160
MAX_PROVIDER_LENGTH = 256
MAX_APP_LENGTH = 260

_TIME = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d+)?(Z|[+-]\d{2}:\d{2})$"
)
_SAFE_NAME = re.compile(r"^[a-z_]{1,32}$")
_SCRUBS = (
    (re.compile(r"[A-Za-z]:\\Users\\[^\\\s]+", re.IGNORECASE), r"C:\\Users\\<user>"),
    (re.compile(r"\\\\[^\\\s]+"), r"\\\\<host>"),
    (re.compile(r"S-1-\d+(?:-\d+)+"), "<sid>"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "<email>"),
    (re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b"), "<mac>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "<ip>"),
    (re.compile(r"\b(?:[0-9A-Fa-f]{1,4}:){2,7}[0-9A-Fa-f]{1,4}\b"), "<ip>"),
)


class WinlogFileError(ValueError):
    """The file as a whole can't be imported (bad header, not UTF-8...)."""


class _RecordProblem(Exception):
    pass


@dataclass(frozen=True)
class RecordError:
    line: int
    message: str  # names the field and the problem, never the value


@dataclass
class WinlogImportResult:
    inserted: int = 0
    duplicates: int = 0
    errors: list[RecordError] = field(default_factory=list)


@dataclass(frozen=True)
class WinlogRecord:
    time: datetime  # aware, whole seconds
    log: str
    record_id: int
    provider: str
    event_id: int
    level: int
    app: str | None
    message: str | None

    @property
    def dedup_key(self) -> str:
        return f"{self.log}:{self.record_id}:{_utc_text(self.time)}"


def scrub_message(text: str | None) -> str | None:
    """First line only, personal identifiers replaced, at most 160 characters."""
    if text is None:
        return None
    lines = text.strip().splitlines()
    if not lines:
        return None
    first = lines[0].strip()
    for pattern, replacement in _SCRUBS:
        first = pattern.sub(replacement, first)
    return first[:MAX_MESSAGE_LENGTH] or None


def _utc_text(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _offset_text(moment: datetime) -> str:
    offset = moment.utcoffset() or timedelta(0)
    minutes = int(offset.total_seconds() // 60)
    sign = "+" if minutes >= 0 else "-"
    return f"{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_header(line: str) -> tuple[str, ...]:
    """Validate the header line; returns the declared fields."""
    try:
        header = json.loads(line)
    except json.JSONDecodeError:
        raise WinlogFileError("line 1: the header is not valid JSON") from None
    if not isinstance(header, dict) or header.get("format") != FORMAT:
        raise WinlogFileError(f"line 1: not an Ayin winlog export (format must be {FORMAT!r})")
    if header.get("version") != VERSION:
        raise WinlogFileError(f"line 1: unsupported version (this Ayin reads {VERSION})")
    fields = header.get("fields")
    if not isinstance(fields, list) or not all(isinstance(f, str) for f in fields):
        raise WinlogFileError("line 1: 'fields' must be a list of field names")
    extra = [f for f in fields if f not in ALLOWED_FIELDS]
    if extra:
        raise WinlogFileError(
            "line 1: the header declares fields outside the allow-list "
            f"({len(extra)} unexpected); only {', '.join(ALLOWED_FIELDS)} are accepted"
        )
    missing = [f for f in REQUIRED_FIELDS if f not in fields]
    if missing:
        raise WinlogFileError(f"line 1: the header does not declare {', '.join(missing)}")
    return tuple(fields)


def parse_record(line: str, declared: tuple[str, ...]) -> WinlogRecord:
    """One record line -> WinlogRecord, or _RecordProblem with a value-free reason."""
    try:
        raw = json.loads(line)
    except json.JSONDecodeError:
        raise _RecordProblem("not valid JSON") from None
    if not isinstance(raw, dict):
        raise _RecordProblem("not a JSON object")
    for key in raw:
        if key not in ALLOWED_FIELDS:
            name = f"field {key!r}" if isinstance(key, str) and _SAFE_NAME.match(key) else "a field"
            raise _RecordProblem(f"{name}: not in the allow-list")
        if key not in declared:
            raise _RecordProblem(f"field {key!r}: not declared in the header")
    for key in REQUIRED_FIELDS:
        if key not in raw or raw[key] is None:
            raise _RecordProblem(f"field {key!r}: missing")

    match = _TIME.match(raw["time"]) if isinstance(raw["time"], str) else None
    if not match:
        raise _RecordProblem("field 'time': must be ISO 8601 with an offset, e.g. +01:00")
    try:
        offset = "+00:00" if match.group(2) == "Z" else match.group(2)
        moment = datetime.fromisoformat(match.group(1) + offset)
    except ValueError:
        raise _RecordProblem("field 'time': not a valid date and time") from None

    if raw["log"] not in LOGS:
        raise _RecordProblem(f"field 'log': must be one of {', '.join(LOGS)}")
    if not _is_int(raw["record_id"]) or raw["record_id"] < 0:
        raise _RecordProblem("field 'record_id': must be a whole number >= 0")
    provider = raw["provider"]
    if not isinstance(provider, str) or not provider.strip() or len(provider) > MAX_PROVIDER_LENGTH:
        raise _RecordProblem(
            f"field 'provider': must be text of 1-{MAX_PROVIDER_LENGTH} characters"
        )
    if not _is_int(raw["event_id"]) or not 0 <= raw["event_id"] <= 65535:
        raise _RecordProblem("field 'event_id': must be a whole number 0-65535")
    if not _is_int(raw["level"]) or not 0 <= raw["level"] <= 255:
        raise _RecordProblem("field 'level': must be a whole number 0-255")

    app = raw.get("app")
    if app is not None:
        if not isinstance(app, str) or len(app) > MAX_APP_LENGTH:
            raise _RecordProblem(f"field 'app': must be text of at most {MAX_APP_LENGTH} chars")
        # A file name only, never a path (the path can contain the user name).
        app = re.split(r"[\\/]", app.strip())[-1].lower() or None
    message = raw.get(MESSAGE_FIELD)
    if message is not None and not isinstance(message, str):
        raise _RecordProblem("field 'message': must be text")

    return WinlogRecord(
        time=moment,
        log=raw["log"],
        record_id=raw["record_id"],
        provider=provider.strip(),
        event_id=raw["event_id"],
        level=raw["level"],
        app=app,
        message=scrub_message(message),
    )


def import_winlog(
    conn: sqlite3.Connection,
    path: str | Path,
    mapping: WinlogMapping | None = None,
    source: str = SOURCE,
    account_id: int | None = None,
) -> WinlogImportResult:
    path = Path(path)
    mapping = mapping or WinlogMapping.from_config()
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise WinlogFileError("the file is not UTF-8 text") from None
    lines = text.splitlines()
    if not lines:
        raise WinlogFileError("the file is empty")
    declared = parse_header(lines[0])

    result = WinlogImportResult()
    with conn:
        if account_id is None:
            account_id = accounts.account_id_for(conn, PLATFORM)
        batch_id = _batch_id(conn, source, path, hashlib.sha256(data).hexdigest(), len(lines) - 1)
        for number, line in enumerate(lines[1:], start=2):
            if not line.strip():
                continue
            try:
                record = parse_record(line, declared)
            except _RecordProblem as problem:
                result.errors.append(RecordError(number, str(problem)))
                continue
            if _insert(conn, record, mapping, source, path.name, number, batch_id, account_id):
                result.inserted += 1
            else:
                result.duplicates += 1
    return result


def _batch_id(
    conn: sqlite3.Connection, source: str, path: Path, file_hash: str, row_count: int
) -> int:
    row = conn.execute(
        "SELECT id FROM import_batches WHERE file_hash = ? AND profile = ?",
        (file_hash, PROFILE_NAME),
    ).fetchone()
    if row:
        return row["id"]
    return conn.execute(
        "INSERT INTO import_batches (source, profile, parser_version, file_path, file_hash,"
        " row_count) VALUES (?, ?, ?, ?, ?, ?)",
        (source, PROFILE_NAME, PARSER_VERSION, str(path), file_hash, row_count),
    ).lastrowid


def _insert(
    conn: sqlite3.Connection,
    record: WinlogRecord,
    mapping: WinlogMapping,
    source: str,
    file_name: str,
    line: int,
    batch_id: int,
    account_id: int,
) -> bool:
    metadata = {
        "log": record.log,
        "record_id": record.record_id,
        "provider": record.provider,
        "event_id": record.event_id,
        "level": record.level,
        "app": record.app,
    }
    try:
        conn.execute(
            """
            INSERT INTO events (
                ts, tz_offset, ts_utc, ts_precision, source, type, text, metadata,
                dedup_key, source_file, source_line, import_batch_id, account_id
            ) VALUES (?, ?, ?, 'second', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.time.replace(tzinfo=None).isoformat(timespec="seconds"),
                _offset_text(record.time),
                _utc_text(record.time),
                source,
                mapping.type_for(record.log, record.provider, record.event_id),
                record.message or record.provider,
                json.dumps(metadata, ensure_ascii=False, sort_keys=True),
                record.dedup_key,
                file_name,
                line,
                batch_id,
                account_id,
            ),
        )
    except sqlite3.IntegrityError:
        return False
    return True

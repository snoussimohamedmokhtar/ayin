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

from ayin import accounts
from ayin.jsonfile import DEFAULT_MAX_ENTRIES, DEFAULT_MAX_MB, JsonFileError, load_single_json
from ayin.social import SOURCE, calibrate
from ayin.social import stats as social_stats
from ayin.social.mapping import SocialMapping, Stream, parse_offset
from ayin.social.secret import Hasher, SecretError, open_hasher
from ayin.social.select import SelectorError, find_chain, select

PARSER_VERSION = "1"
MAX_ENUM_VALUE_LENGTH = 40
# A category set bigger than this must repeat: free text rarely does. Smaller sets can't carry it.
ENUM_REPEAT_CHECK_ABOVE = 10
ENUM_MIN_AVERAGE_OCCURRENCES = 20

_TIME = re.compile(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})( UTC)?\Z")
_WHOLE_NUMBER = re.compile(r"\d{1,3}(?:[,. \u00a0\u202f']\d{3})+|\d+")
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
    empty: Counter[str] = field(default_factory=Counter)  # kept, but this field was empty


@dataclass
class ImportResult:
    streams: list[StreamResult] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # whole-import refusals (dry run lists all)
    summaries: list[social_stats.StreamStats] = field(default_factory=list)  # dry run only
    dry_run: bool = False
    account: str | None = None  # the label the export went into
    own_account_messages: int = 0  # DMs whose partner is one of the person's own accounts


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
    sender: str | None = None  # normalised name of a received message's sender; memory only
    partner_name: str | None = None  # the one other party of the conversation; memory only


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


def _is_empty(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def whole_number(value: object) -> int | None:
    """An integer from a JSON integer or from digits as text ('1,234', ' 12 '), else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if _WHOLE_NUMBER.fullmatch(text):
            return int("".join(ch for ch in text if ch.isdigit()))
    return None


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
) -> tuple[list[_Raw], list[RecordError], Counter[str]]:
    """Reduce records to the mapped fields. Only the time is essential: a record is dropped
    (and reported as an error) only when its time is missing or invalid, or a field holds
    something that is not even the right kind of thing. An empty optional field keeps the
    record, without that field, and is counted in `empty`."""
    raws: list[_Raw] = []
    errors: list[RecordError] = []
    empty: Counter[str] = Counter()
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
                value = record.get(name)
                if _is_empty(value):
                    empty[name] += 1
                elif isinstance(value, str):
                    raw.content[kind] = value
                else:
                    raise _Problem(f"field '{name}': must be text")
            if stream.direction_field:
                sender = record.get(stream.direction_field)
                if _is_empty(sender):
                    empty[stream.direction_field] += 1
                    raw.direction = "unknown"
                elif isinstance(sender, str):
                    name = normalize_name(sender)
                    same = name == username
                    raw.direction = "sent" if same else "received"
                    if not same and name:
                        raw.sender = name
                else:
                    raise _Problem(f"field '{stream.direction_field}': must be text")
            if stream.value_field:
                value = record.get(stream.value_field)
                if _is_empty(value):
                    empty[stream.value_field] += 1
                else:
                    raw.value = whole_number(value)
                    if raw.value is None:
                        raise _Problem(f"field '{stream.value_field}': must be a whole number")
            if stream.calibrate_field:
                epoch = record.get(stream.calibrate_field)
                if isinstance(epoch, int | float) and not isinstance(epoch, bool):
                    # milliseconds look like >1e11 seconds
                    raw.epoch = epoch / 1000 if epoch > 1e11 else float(epoch)
            for name, _limit in stream.enums:
                value = record.get(name)
                if _is_empty(value):
                    empty[name] += 1
                    continue
                if not isinstance(value, str):
                    raise _Problem(f"field '{name}': must be text")
                raw.enums[name] = value
        except _Problem as problem:
            errors.append(RecordError(index, str(problem)))
            continue
        raws.append(raw)
    return raws, errors, empty


@dataclass(frozen=True)
class ErrorGroup:
    stream: str
    message: str
    count: int
    first: tuple[int, ...]  # the first record numbers


def summarize_errors(result: ImportResult, first: int = 3) -> list[ErrorGroup]:
    """Errors grouped by stream and reason, biggest group first. Nothing is cut off."""
    groups: dict[tuple[str, str], list[int]] = {}
    for stream in result.streams:
        for error in stream.errors:
            groups.setdefault((stream.name, error.message), []).append(error.index)
    ordered = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    return [ErrorGroup(s, m, len(i), tuple(i[:first])) for (s, m), i in ordered]


def _enum_problems(stream: Stream, raws: list[_Raw]) -> list[str]:
    """Why an enum field could be carrying free text (messages never contain values)."""
    problems = []
    for name, limit in stream.enums:
        values = [r.enums[name] for r in raws if name in r.enums]
        distinct = set(values)
        where = f"stream '{stream.name}': field '{name}'"
        if len(distinct) > limit:
            problems.append(
                f"{where} has {len(distinct):,} distinct values (the mapping allows {limit}); "
                "it may hold free text"
            )
        elif len(distinct) > ENUM_REPEAT_CHECK_ABOVE and (
            len(values) / len(distinct) < ENUM_MIN_AVERAGE_OCCURRENCES
        ):
            problems.append(
                f"{where} has {len(distinct):,} distinct values over {len(values):,} records "
                f"(average {len(values) / len(distinct):.1f} per value; at least "
                f"{ENUM_MIN_AVERAGE_OCCURRENCES} are needed); it may hold free text"
            )
        if not all(_ENUM_VALUE.match(v) for v in distinct):
            problems.append(f"{where} has values that do not look like short category names")
    return problems


def _username(
    root: object, mapping: SocialMapping, problems: list[str]
) -> tuple[str | None, str | None]:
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
        problems.append(
            f"the profile user name is ambiguous: {len(names)} different '{chain[-1]}' values "
            f"under '{chain[-2] if len(chain) > 1 else chain[0]}'"
        )
        return None, None  # no reason: an override must not resolve an ambiguity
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
    if raw.direction == "sent":
        return stream.type_sent or ""
    if raw.direction == "unknown":
        return stream.type_unknown or f"{stream.name}_unknown"
    return stream.type_received or ""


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


def _assign_partners(raws: list[_Raw]) -> None:
    """In a conversation with exactly one other sender, that sender is the partner.

    Groups with several senders have no single partner. Names stay in memory.
    """
    senders: dict[str | None, set[str]] = {}
    for raw in raws:
        if raw.sender:
            senders.setdefault(raw.group_key, set()).add(raw.sender)
    for raw in raws:
        found = senders.get(raw.group_key, set())
        single = raw.group_key is not None and len(found) == 1
        raw.partner_name = next(iter(found)) if single else None


def _keyed(
    mapping: SocialMapping, stream: Stream, raws: list[_Raw], hasher: Hasher
) -> list[tuple[_Raw, str, dict[str, str]]]:
    """(record, dedup key, hashes to store) for every record, in order."""
    prefix = f"{mapping.platform}|{stream.name}|"
    seen: Counter[tuple[str, str]] = Counter()
    keyed = []
    for raw in raws:
        identity, hashes = _identity(stream, raw, hasher)
        seen[(raw.time_text, identity)] += 1
        count = seen[(raw.time_text, identity)]
        keyed.append((raw, f"{prefix}{raw.time_text}|{identity}|{count}", hashes))
    return keyed


def _upsert_stream(
    conn: sqlite3.Connection,
    mapping: SocialMapping,
    stream: Stream,
    keyed: list[tuple[_Raw, str, dict[str, str]]],
    hasher: Hasher,
    local_offset: str,
    batch_id: int,
    file_name: str,
    result: StreamResult,
    account_id: int,
) -> None:
    local_tz = parse_offset(local_offset)
    prefix = f"{mapping.platform}|{stream.name}|"
    existing = {
        row["dedup_key"]: (row["ts"], row["tz_offset"], row["ts_utc"], row["partner"])
        for row in conn.execute(
            "SELECT dedup_key, ts, tz_offset, ts_utc, json_extract(metadata, '$.partner')"
            " AS partner FROM events"
            " WHERE source = ? AND account_id = ? AND substr(dedup_key, 1, ?) = ?",
            (SOURCE, account_id, len(prefix), prefix),
        )
    }
    inserts: list[tuple] = []
    updates: list[tuple] = []
    partner_updates: list[tuple] = []
    for raw, key, hashes in keyed:
        partner = (
            hasher.digest(_account_kind(mapping.platform), raw.partner_name)
            if raw.partner_name
            else None
        )
        local = raw.moment_utc.astimezone(local_tz)
        times = (
            local.replace(tzinfo=None).isoformat(timespec="seconds"),
            local_offset,
            raw.moment_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        if key in existing:
            old = existing[key]
            changed = False
            if old[:3] != times:
                updates.append((*times, batch_id, SOURCE, account_id, key))
                changed = True
            if partner is not None and old[3] != partner:
                partner_updates.append((partner, SOURCE, account_id, key))
                changed = True
            if changed:
                result.updated += 1
            else:
                result.unchanged += 1
            continue
        existing[key] = (*times, partner)
        metadata = {"platform": mapping.platform, "stream": stream.name, **hashes}
        if raw.direction:
            metadata["direction"] = raw.direction
        if partner is not None:
            metadata["partner"] = partner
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
                account_id,
            )
        )
        result.inserted += 1
    conn.executemany(
        """
        INSERT INTO events (ts, tz_offset, ts_utc, ts_precision, source, type, value, unit,
                            metadata, dedup_key, source_file, source_line, import_batch_id,
                            account_id)
        VALUES (?, ?, ?, 'second', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        inserts,
    )
    conn.executemany(
        "UPDATE events SET ts = ?, tz_offset = ?, ts_utc = ?, import_batch_id = ?"
        " WHERE source = ? AND account_id = ? AND dedup_key = ?",
        updates,
    )
    conn.executemany(
        "UPDATE events SET metadata = json_set(metadata, '$.partner', ?)"
        " WHERE source = ? AND account_id = ? AND dedup_key = ?",
        partner_updates,
    )


def _account_kind(platform: str) -> str:
    """The hash domain of account identities, and of DM partners (to recognise own accounts)."""
    return f"account:{platform}"


def import_social(
    conn: sqlite3.Connection | None,
    path: Path,
    mapping: SocialMapping,
    local_offset: str,
    max_mb: float = DEFAULT_MAX_MB,
    max_entries: int = DEFAULT_MAX_ENTRIES,
    username_override: str | None = None,
    dry_run: bool = False,
    account: str | None = None,
    accept_new_identity: bool = False,
) -> ImportResult:
    """Import one export atomically. Raises SocialImportError (nothing is changed).

    `account` is the label the export goes to (created if new; optional when the platform has
    exactly one account). The export's account identity, a keyed hash of its profile user name,
    must match the one stored for that label.

    With `dry_run` everything is validated and every problem is collected into the result;
    nothing is written, the database is not needed and the secret key is not created.
    """
    try:
        root, data = load_single_json(path, max_mb, max_entries)
    except JsonFileError as exc:
        raise SocialImportError(str(exc)) from None
    result = ImportResult(dry_run=dry_run)
    problems = result.problems
    username = None
    if any(s.direction_field for s in mapping.streams):
        username, reason = _username(root, mapping, problems)
        if username is None and reason:
            fallback = normalize_name(username_override) if username_override else ""
            if fallback and conn is not None and not dry_run and (
                len(accounts.list_accounts(conn, mapping.platform)) > 1
            ):
                problems.append(
                    f"the profile user name could not be found ({reason}), and the username "
                    "in settings.toml cannot tell which of several accounts this export is from"
                )
            elif fallback:
                username = fallback
                result.notes.append(
                    f"profile user name not found in the export ({reason}); "
                    "using the username from settings.toml"
                )
            else:
                problems.append(
                    f"the profile user name could not be found: {reason}. Sent and received "
                    "messages cannot be told apart. You can set username in settings.toml "
                    "for exports without a profile name"
                )

    extracted: list[tuple[Stream, list[_Raw], StreamResult]] = []
    for stream in mapping.streams:
        try:
            selection = select(root, stream.select, stream.name, mapping.exclude)
        except SelectorError as exc:
            problems.append(str(exc))
            continue
        raws, errors, empty = _extract(stream, selection.node, mapping, username or "")
        _assign_partners(raws)
        problems.extend(_enum_problems(stream, raws))
        stream_result = StreamResult(
            stream.name,
            found=len(raws) + len(errors),
            copies=selection.copies,
            errors=errors,
            empty=empty,
        )
        if selection.copies > 1:
            result.notes.append(
                f"stream '{stream.name}': {selection.copies} identical copies of the list "
                "found, used 1"
            )
        extracted.append((stream, raws, stream_result))
        result.streams.append(stream_result)

    if problems and not dry_run:
        raise SocialImportError("\n".join([*problems, "nothing was imported"]))
    if dry_run:
        result.summaries = _summaries(mapping, extracted, local_offset)
    else:
        _write(
            conn, path, data, mapping, extracted, local_offset, result, username, account,
            accept_new_identity,
        )
        _add_warnings(result, extracted)
    if not problems:
        _calibrate(result, mapping, extracted)
    return result


def _summaries(
    mapping: SocialMapping,
    extracted: list[tuple[Stream, list[_Raw], StreamResult]],
    local_offset: str,
) -> list[social_stats.StreamStats]:
    tz = parse_offset(local_offset)
    out = []
    for stream, raws, _ in extracted:
        moments = [r.moment_utc.astimezone(tz) for r in raws]
        sides = Counter(r.direction for r in raws)
        entry = social_stats.from_moments(
            mapping.platform,
            stream.name,
            moments,
            sent=sides["sent"] if stream.direction_field else None,
            received=sides["received"] if stream.direction_field else None,
            unknown=sides["unknown"] if stream.direction_field else None,
        )
        if entry:
            out.append(entry)
    return out


def _write(
    conn: sqlite3.Connection,
    path: Path,
    data: bytes,
    mapping: SocialMapping,
    extracted: list[tuple[Stream, list[_Raw], StreamResult]],
    local_offset: str,
    result: ImportResult,
    username: str | None,
    account_label: str | None,
    accept_new_identity: bool,
) -> None:
    try:
        with conn:
            hasher = open_hasher(conn)
            account = accounts.choose(conn, mapping.platform, account_label)
            identity = (
                hasher.digest(_account_kind(mapping.platform), username) if username else None
            )
            decision = accounts.judge_identity(conn, account, identity)
            keyed = [
                (stream, _keyed(mapping, stream, raws, hasher)) for stream, raws, _ in extracted
            ]
            if decision.check_overlap and not accept_new_identity:
                _require_overlap(conn, account, [k for _, items in keyed for _, k, _ in items])
            if decision.fill and identity is not None:
                accounts.store_identity(conn, account, identity)
                result.notes.append("the account identity was stored for this label")
            elif decision.note:
                result.notes.append(decision.note)
            result.account = account.label
            batch = _batch_id(
                conn,
                mapping.platform,
                path.name,
                hashlib.sha256(data).hexdigest(),
                sum(len(raws) for _, raws, _ in extracted),
            )
            for (stream, items), (_, _, stream_result) in zip(keyed, extracted, strict=True):
                _upsert_stream(
                    conn, mapping, stream, items, hasher, local_offset, batch, path.name,
                    stream_result, account.id,
                )
            result.own_account_messages = _count_own_messages(conn, mapping.platform, account.id)
    except SecretError as exc:
        raise SocialImportError(str(exc)) from None
    except accounts.AccountError as exc:
        raise SocialImportError(str(exc)) from None


def _count_own_messages(conn: sqlite3.Connection, platform: str, account_id: int) -> int:
    """Stored direct messages of this account whose partner is one of the person's accounts."""
    own = [a.identity_hash for a in accounts.list_accounts(conn, platform) if a.identity_hash]
    if not own:
        return 0
    marks = ", ".join("?" * len(own))
    return conn.execute(
        f"SELECT COUNT(*) FROM events WHERE source = ? AND account_id = ?"
        f" AND json_extract(metadata, '$.partner') IN ({marks})",
        (SOURCE, account_id, *own),
    ).fetchone()[0]


def _require_overlap(
    conn: sqlite3.Connection, account: accounts.Account, keys: list[str]
) -> None:
    """An account with events but no stored identity takes a first identity only from an export
    that shares records with those events: otherwise it may be another account's export."""
    wanted = set(keys)
    stored = 0
    for row in conn.execute(
        "SELECT dedup_key FROM events WHERE source = ? AND account_id = ?", (SOURCE, account.id)
    ):
        stored += 1
        if row[0] in wanted:
            return
    raise SocialImportError(
        f"none of the {len(wanted)} records in this export match the {stored} events already "
        f"stored for this label, which has no account identity yet, so it may be another "
        "account's export. Nothing was imported. If it really is this account, run again with "
        "--accept-new-identity"
    )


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

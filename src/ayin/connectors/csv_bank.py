"""Profile-driven CSV bank statement connector.

Dedup is content-based (reference number, or date+description+amount+an
occurrence counter) and deliberately excludes the file name/hash, so
importing two overlapping statement exports for the same account does not
double-count the transactions that appear in both.
"""

from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

from ayin import accounts
from ayin.connectors.profiles.base import BankProfile

PARSER_VERSION = "1"
BANK_PLATFORM = "bank"


@dataclass
class RowError:
    line: int
    raw: dict  # for programmatic use; never print it (it is the user's real data)
    message: str  # a fixed reason that never echoes cell contents


@dataclass
class ImportResult:
    inserted: int = 0
    duplicates: int = 0
    errors: list[RowError] = field(default_factory=list)


class _RowProblem(Exception):
    """A row that can't be parsed. The text is a fixed reason, never cell contents."""


def _parse_row(raw: dict, profile: BankProfile) -> tuple[date, str, int, str | None]:
    # Exception text from strptime/float can echo the cell, so only fixed
    # reasons leave this function.
    try:
        day = _parse_date(raw[profile.date_column], profile)
    except KeyError:
        raise _RowProblem(f"missing column {profile.date_column!r}") from None
    except (ValueError, AttributeError):
        raise _RowProblem(f"invalid date (expected {profile.date_format})") from None
    try:
        description = raw[profile.description_column].strip()
    except KeyError:
        raise _RowProblem(f"missing column {profile.description_column!r}") from None
    except AttributeError:
        raise _RowProblem("missing description") from None
    try:
        amount_minor = _extract_amount_minor(raw, profile)
    except KeyError as exc:
        raise _RowProblem(f"missing column {exc.args[0]!r}") from None
    except (ValueError, AttributeError):
        raise _RowProblem("invalid amount") from None
    reference = None
    if profile.reference_column:
        reference = (raw.get(profile.reference_column) or "").strip() or None
    return day, description, amount_minor, reference


def _parse_offset(tz_offset: str) -> timezone:
    sign = 1 if tz_offset[0] == "+" else -1
    hours, minutes = tz_offset[1:].split(":")
    return timezone(sign * timedelta(hours=int(hours), minutes=int(minutes)))


def _parse_date(raw: str, profile: BankProfile) -> date:
    return datetime.strptime(raw.strip(), profile.date_format).date()


def _parse_decimal_to_minor(raw: str, profile: BankProfile) -> int:
    normalized = raw.strip().replace(profile.decimal_separator, ".")
    amount = float(normalized)
    return round(amount * (10**profile.decimal_places))


def _extract_amount_minor(raw: dict, profile: BankProfile) -> int:
    if profile.amount_column is not None:
        return _parse_decimal_to_minor(raw[profile.amount_column], profile)

    debit_raw = (raw.get(profile.debit_column) or "").strip()
    credit_raw = (raw.get(profile.credit_column) or "").strip()
    debit = abs(_parse_decimal_to_minor(debit_raw, profile)) if debit_raw else 0
    credit = _parse_decimal_to_minor(credit_raw, profile) if credit_raw else 0
    return credit - debit


def _to_ts_fields(day: date, profile: BankProfile) -> tuple[str, str, str]:
    local_dt = datetime(day.year, day.month, day.day, tzinfo=_parse_offset(profile.tz_offset))
    utc_dt = local_dt.astimezone(UTC)
    ts = local_dt.strftime("%Y-%m-%dT%H:%M:%S")
    ts_utc = utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return ts, profile.tz_offset, ts_utc


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _get_or_create_batch(
    conn: sqlite3.Connection, source: str, profile: BankProfile, path: Path, row_count: int
) -> int:
    file_hash = _file_hash(path)
    try:
        cur = conn.execute(
            """
            INSERT INTO import_batches
                (source, profile, parser_version, file_path, file_hash, row_count)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (source, profile.name, PARSER_VERSION, str(path), file_hash, row_count),
        )
        conn.commit()
        return cur.lastrowid
    except sqlite3.IntegrityError:
        row = conn.execute(
            "SELECT id FROM import_batches WHERE file_hash = ? AND profile = ?",
            (file_hash, profile.name),
        ).fetchone()
        return row["id"]


def import_csv(
    conn: sqlite3.Connection,
    csv_path: str | Path,
    profile: BankProfile,
    source: str = "bank_csv",
    account_id: int | None = None,
) -> ImportResult:
    path = Path(csv_path)
    if account_id is None:
        account_id = accounts.account_id_for(conn, BANK_PLATFORM)
        conn.commit()
    raw_rows = list(
        csv.DictReader(
            path.read_text(encoding=profile.encoding).splitlines(),
            delimiter=profile.delimiter,
        )
    )

    batch_id = _get_or_create_batch(conn, source, profile, path, len(raw_rows))

    result = ImportResult()
    occurrence_counts: dict[tuple, int] = defaultdict(int)

    for line_number, raw in enumerate(raw_rows, start=2):  # header is line 1
        try:
            day, description, amount_minor, reference = _parse_row(raw, profile)
        except _RowProblem as problem:
            result.errors.append(RowError(line=line_number, raw=raw, message=str(problem)))
            continue

        if reference:
            dedup_key = f"ref:{reference}"
        else:
            group = (day.isoformat(), description, amount_minor, profile.currency)
            occurrence_counts[group] += 1
            dedup_key = (
                f"{day.isoformat()}|{description}|{amount_minor}|"
                f"{profile.currency}|{occurrence_counts[group]}"
            )

        ts, tz_offset, ts_utc = _to_ts_fields(day, profile)
        metadata = json.dumps({"profile": profile.name, "raw": raw}, ensure_ascii=False)

        try:
            conn.execute(
                """
                INSERT INTO events (
                    ts, tz_offset, ts_utc, ts_precision, source, type,
                    amount_minor, currency, text, metadata,
                    dedup_key, source_file, source_line, import_batch_id, account_id
                ) VALUES (?, ?, ?, 'day', ?, 'transaction', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    tz_offset,
                    ts_utc,
                    source,
                    amount_minor,
                    profile.currency,
                    description,
                    metadata,
                    dedup_key,
                    path.name,
                    line_number,
                    batch_id,
                    account_id,
                ),
            )
            result.inserted += 1
        except sqlite3.IntegrityError:
            result.duplicates += 1

    conn.commit()
    return result

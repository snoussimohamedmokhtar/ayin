"""Reading JSON / JSON Lines files and ZIPs of them, safely, in memory.

Shared by `ayin inspect` and the social-export connector. Nothing here writes to disk or
extracts archives. Error messages never contain file content.
"""

from __future__ import annotations

import codecs
import json
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path

DEFAULT_MAX_MB = 200.0
DEFAULT_MAX_ENTRIES = 50
JSON_SUFFIXES = (".json", ".jsonl", ".ndjson")


class JsonFileError(Exception):
    """A problem that can be shown to the user (never contains file content)."""


def n(number: int) -> str:
    """Counts are always printed with thousands separators."""
    return f"{number:,}"


def decode(data: bytes) -> str:
    try:
        if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            return data.decode("utf-16")
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise JsonFileError("not valid UTF-8 or UTF-16 text") from None


def parse_document(data: bytes) -> tuple[object, str, list[int]]:
    """(parsed value, "JSON" or "JSON Lines", numbers of lines that failed to parse)."""
    text = decode(data)
    try:
        return json.loads(text), "JSON", []
    except (ValueError, RecursionError) as exc:
        whole = exc
    records: list[object] = []
    bad: list[int] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except (ValueError, RecursionError):
            value = None
        if isinstance(value, dict | list):
            records.append(value)
        else:
            bad.append(number)
    if records and len(bad) <= len(records):
        return records, "JSON Lines", bad
    where = ""
    if isinstance(whole, json.JSONDecodeError):
        where = f" (as JSON: line {n(whole.lineno)}, column {n(whole.colno)})"
    raise JsonFileError("not valid JSON or JSON Lines" + where)


def _zip_documents(
    path: Path, limit: int, max_entries: int
) -> Iterator[tuple[str, bytes, dict[str, int]]]:
    """(entry name, bytes, archive facts) for each JSON entry, read in memory only."""
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        raise JsonFileError("not a readable ZIP archive") from None
    with archive:
        infos = archive.infolist()
        if len(infos) > max_entries:
            raise JsonFileError(
                f"archive has {n(len(infos))} entries, over the limit of {n(max_entries)} "
                "(raise it with --max-entries)"
            )
        declared = sum(i.file_size for i in infos)
        if declared > limit:
            raise JsonFileError(
                f"archive expands to {declared / 1e6:,.1f} MB, over the limit of "
                f"{limit / 1e6:,.1f} MB (raise it with --max-size-mb)"
            )
        wanted = sorted(
            (i for i in infos if not i.is_dir() and i.filename.lower().endswith(JSON_SUFFIXES)),
            key=lambda i: i.filename,
        )
        facts = {
            "entries": len(infos),
            "inspected": 0,
            "skipped": len([i for i in infos if not i.is_dir()]) - len(wanted),
            "encrypted": 0,
        }
        remaining = limit
        for info in wanted:
            if info.flag_bits & 0x1:
                facts["encrypted"] += 1
                continue
            try:
                with archive.open(info) as handle:
                    data = handle.read(remaining + 1)
            except (zipfile.BadZipFile, RuntimeError, NotImplementedError, zlib.error, OSError):
                raise JsonFileError("cannot read an entry of the archive") from None
            if len(data) > remaining:
                raise JsonFileError(
                    f"archive expands beyond the limit of {limit / 1e6:,.1f} MB "
                    "(raise it with --max-size-mb)"
                )
            remaining -= len(data)
            facts["inspected"] += 1
            yield info.filename, data, facts


def read_documents(
    path: Path,
    max_mb: float = DEFAULT_MAX_MB,
    max_entries: int = DEFAULT_MAX_ENTRIES,
) -> tuple[bool, Iterator[tuple[str, bytes, dict[str, int]]]]:
    """(is_zip, documents). A plain file yields one document named after nothing ("")."""
    limit = int(max_mb * 1_000_000)
    try:
        if not path.is_file():
            raise JsonFileError("not a file")
        size = path.stat().st_size
    except OSError as exc:
        raise JsonFileError(f"cannot read the file: {exc.strerror or 'error'}") from None
    if size > limit:
        raise JsonFileError(
            f"the file is {size / 1e6:,.1f} MB, over the limit of {limit / 1e6:,.1f} MB "
            "(raise it with --max-size-mb)"
        )
    if zipfile.is_zipfile(path):
        return True, _zip_documents(path, limit, max_entries)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise JsonFileError(f"cannot read the file: {exc.strerror or 'error'}") from None
    return False, iter([("", data, {})])


def load_single_json(
    path: Path,
    max_mb: float = DEFAULT_MAX_MB,
    max_entries: int = DEFAULT_MAX_ENTRIES,
) -> tuple[object, bytes]:
    """The parsed JSON of a .json file, or of the one JSON entry of a .zip, and its bytes."""
    is_zip, documents = read_documents(path, max_mb, max_entries)
    found = list(documents)
    if not found:
        raise JsonFileError("the archive holds no JSON files")
    if len(found) > 1:
        raise JsonFileError(f"the archive holds {n(len(found))} JSON files; expected exactly 1")
    data = found[0][1]
    root, kind, _bad = parse_document(data)
    if kind != "JSON":
        raise JsonFileError("expected one JSON document, not JSON Lines")
    return root, data

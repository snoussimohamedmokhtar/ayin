"""Walks Takeout zips and folders and streams the Google activity records they hold.

Only these members are opened: My Activity and YouTube history (JSON or HTML), and Chrome's
History.json. Folders for Maps, Gmail, Photos and the Assistant are never opened, so no
location, mail, photo or audio record is even read. Memory stays bounded: one record at a time.
"""

from __future__ import annotations

import csv
import hashlib
import zipfile
import zlib
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ayin.google import readers, rules, times
from ayin.takeout import products
from ayin.takeout.archive import (
    TakeoutError,
    collect,
    members,
    open_archive,
    open_member,
)
from ayin.takeout.htmlstream import HtmlStreamError
from ayin.takeout.jsonstream import JsonStreamError

DEFAULT_MAX_MEMBER_MB = 4000.0

_READ_ERRORS = (
    JsonStreamError,
    HtmlStreamError,
    TakeoutError,
    csv.Error,
    UnicodeDecodeError,
    zipfile.BadZipFile,
    zlib.error,
    EOFError,
    OSError,
    RuntimeError,
    NotImplementedError,
)


@dataclass
class ReadStats:
    exports: int = 0
    files_read: Counter = field(default_factory=Counter)  # "json activity", "html activity", ...
    files_not_opened: int = 0  # the Maps, Gmail, Photos and Assistant folders
    files_unreadable: int = 0
    files_too_large: int = 0
    files_encrypted: int = 0
    no_record_found: int = 0  # HTML files with no repeating record


def _is_chrome_history(base: str) -> bool:
    """Takeout names the file `BrowserHistory.json`; older exports used `History.json`."""
    return base.replace(" ", "").replace("_", "") in ("history.json", "browserhistory.json")


def _kind_of(member_name: str, extension: str) -> tuple[str | None, bool]:
    """(ACTIVITY, CHROME or None, whether the folder is one that is never opened)."""
    parts = products.top_level_parts(member_name)
    product, item = products.item_of(parts)
    base = member_name.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    if product == products.MY_ACTIVITY:
        if item in rules.EXCLUDED_ITEMS:
            return None, extension in ("json", "html")
        return readers.ACTIVITY, False
    if product == products.YOUTUBE and item == products.HISTORY:
        return readers.ACTIVITY, False
    if product == products.CHROME and extension == "json" and _is_chrome_history(base):
        return readers.CHROME, False
    return None, False


READ_ERRORS = _READ_ERRORS


def _digest(path: Path, folder_names: list[str] | None = None) -> str:
    """sha256 of a zip file (streamed), or of the member listing of a folder."""
    sha = hashlib.sha256()
    if folder_names is not None:
        sha.update("\n".join(folder_names).encode())
        return sha.hexdigest()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                sha.update(chunk)
    except OSError:
        return ""
    return sha.hexdigest()


def read_exports(
    paths: list[Path],
    policy: times.ZonePolicy,
    stats: ReadStats,
    max_member_mb: float = DEFAULT_MAX_MEMBER_MB,
) -> Iterator[readers.Raw]:
    """Every activity record of the given zips and folders, in file order."""
    exports, _ = collect(paths)
    stats.exports = len(exports)
    max_bytes = int(max_member_mb * 1_000_000)
    for export in exports:
        for part in (export.parts[n] for n in sorted(export.parts)):
            with open_archive(part) as archive:
                listing = [m for m in members(archive)]
                origin = part.name if not export.folder else "folder"
                digest = _digest(
                    part, [f"{m.name}:{m.size}" for m in listing] if export.folder else None
                )
                for member in listing:
                    if member.extension not in ("json", "html"):
                        continue
                    kind, never_open = _kind_of(member.name, member.extension)
                    if never_open:
                        stats.files_not_opened += 1
                        continue
                    if kind is None or (kind == readers.CHROME and member.extension != "json"):
                        continue
                    if member.encrypted:
                        stats.files_encrypted += 1
                        continue
                    if member.size > max_bytes:
                        stats.files_too_large += 1
                        continue
                    label = f"{member.extension} {kind}"
                    try:
                        if member.extension == "json":
                            with open_member(archive, member) as raw:
                                for record in readers.read_json(raw, kind):
                                    record.origin, record.digest = origin, digest
                                    yield record
                        else:
                            count = 0
                            reader = readers.read_html(
                                lambda m=member, a=archive: open_member(a, m), policy
                            )
                            for record in reader:
                                count += 1
                                record.origin, record.digest = origin, digest
                                yield record
                            stats.no_record_found += count == 0
                        stats.files_read[label] += 1
                    except _READ_ERRORS:
                        stats.files_unreadable += 1

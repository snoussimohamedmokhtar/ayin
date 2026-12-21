"""`ayin takeout inspect`: what is in Google Takeout archives, without showing any of it.

Safety rests on the same two layers as `ayin inspect`, made stricter:

1. Construction. Only these things reach the output: product names from the fixed list in
   `products.py` (anything else is "other"), counts, sizes, field types and shape hints, and
   field names from the fixed list of Google's own (`KNOWN_KEYS`). Every other field name
   prints as `<key N>` unless the user asks for `--show-keys`. File and folder names never
   appear. Only YouTube, Chrome, My Activity and Fit have JSON or CSV members opened; every
   other member is counted by extension and size from the archive's directory alone.
2. A check on the finished text: after removing the field names deliberately printed, EVERY
   word left must be one of this tool's own words (no length exemption), and no run of four
   or more digits may remain. Otherwise nothing is printed and the command fails.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
import zlib
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from ayin import jsonpath
from ayin.inspector import (
    MAX_PLAIN_KEYS,
    VOCABULARY,
    Walker,
    _render_record_lists,
    _render_table,
    collapse_keys,
    string_hint,
)
from ayin.takeout import activity, htmlinspect, products
from ayin.takeout.archive import (
    Export,
    Member,
    TakeoutError,
    collect,
    members,
    open_archive,
    open_member,
)
from ayin.takeout.htmlstream import HtmlStreamError
from ayin.takeout.jsonstream import JsonStreamError, iter_records

DEFAULT_MAX_RECORDS = 1_000_000
# The two items whose records are compared with each other, in the order they are named.
DUPLICATE_ITEMS = ((products.YOUTUBE, products.HISTORY), (products.MY_ACTIVITY, "YouTube"))
DEFAULT_MAX_MEMBER_MB = 4000.0
MAX_LABELS = 2000  # distinct unknown field names before objects are treated as maps

# Google's own field names in the formats this tool looks at; the only keys printed by default.
KNOWN_KEYS = frozenset(
    key.casefold()
    for key in (
        "header",
        # identity: where Takeout names the account (Profile and Google Account items)
        "name",
        "givenName",
        "familyName",
        "formattedName",
        "displayName",
        "emails",
        "value",
        "type",
        "birthday",
        "gender",
        "year",
        "month",
        "day",
        "email",
        "profilePhoto",
        "primary",
        "verified",
        "accountId",
        "userId",
        "locale",
        "language",
        "phoneNumbers",
        "nickname",
        "Timestamp",
        "Activity Timestamp",
        "Activity Type",
        "Product Name",
        "User Agent String",
        "IP Address",
        "title",
        "titleUrl",
        "time",
        "products",
        "description",
        "details",
        "name",
        "url",
        "subtitles",
        "activityControls",
        "locationInfos",
        "source",
        "Browser History",
        "favicon_url",
        "page_transition",
        "page_transition_qualifier",
        "client_id",
        "time_usec",
        "Start time",
        "End time",
        "Move Minutes count",
        "Calories (kcal)",
        "Distance (m)",
        "Step count",
        "Average heart rate (bpm)",
        "Max heart rate (bpm)",
        "Min heart rate (bpm)",
        "Average speed (m/s)",
        "Max speed (m/s)",
        "Min speed (m/s)",
        "Heart Points",
        "Low latitude (deg)",
        "Low longitude (deg)",
        "High latitude (deg)",
        "High longitude (deg)",
        "Average weight (kg)",
        "Max weight (kg)",
        "Min weight (kg)",
    )
)
_EPOCH_RANGES = (
    (10**9, 2 * 10**9, 86_400),
    (10**12, 2 * 10**12, 86_400_000),
    (10**15, 2 * 10**15, 86_400_000_000),
)
_DATE_HINTS = ("iso datetime", "datetime", "date YYYY")

_VOCABULARY_TEXT = " ".join(
    [
        products.vocabulary_words(),
        "TAKEOUT zip files in exports members total MB GB EXPORTS export parts part no missing",
        "PRODUCT FILES SIZE json csv html mbox other",
        "RE-EXPORT AS JSON items with HTML files and or CSV none given are not readable zip",
        "archives STRUCTURE inspected records skipped too large could parse",
        "first only NOTE TIME spans days distinct day no known field names print as key",
        "folder folders CSV BOM rows shorter longer than header",
        htmlinspect.VOCABULARY_TEXT,
        activity.VOCABULARY_TEXT,
        "history My Activity Search Maps Assistant Play Store",
        "KEYS hidden shown unless collapsed others N the",
        "IDENTITY file names with an sign NOT FOR PASTING this report shows product names from",
        "your data",
    ]
)
STRICT_VOCABULARY = frozenset(w.lower() for w in re.findall(r"\w+", _VOCABULARY_TEXT)) | VOCABULARY
_WORD = re.compile(r"\w+")
_ISO_DATE = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")


# --- walking records --------------------------------------------------------------------------


class TakeoutWalker(Walker):
    """The generic walker, but field names print only from the known list, and dates counted."""

    def __init__(self, show_keys: bool) -> None:
        super().__init__(hide_keys=False)
        self.show_keys = show_keys
        self.days: dict[str, set[int]] = {}

    def _segment(self, key: str) -> str:
        found = self._segments.get(key)
        if found is None:
            if self.show_keys or key.casefold() in KNOWN_KEYS:
                found = jsonpath.quote_key(key)
                self.printed_keys.add(key)
            else:
                found = self._labels.setdefault(key, f"<key {len(self._labels) + 1}>")
            self._segments[key] = found
        return found

    def _collapse(self, keys: list[str]) -> bool:
        if self.show_keys:
            return super()._collapse(keys)
        if len(keys) > MAX_PLAIN_KEYS or len(self._labels) > MAX_LABELS:
            return True
        if all(k.casefold() in KNOWN_KEYS for k in keys):
            return False
        return collapse_keys(keys)

    def visit(self, value: object, path: str, depth: int = 0) -> None:
        day = _day_of(value)
        if day is not None:
            self.days.setdefault(path, set()).add(day)
        super().visit(value, path, depth)


def _day_of(value: object) -> int | None:
    """The calendar day (proleptic ordinal) of a date-like string or epoch number, if any."""
    if isinstance(value, str):
        if len(value) < 10 or not string_hint(value).startswith(_DATE_HINTS):
            return None
        try:
            return date.fromisoformat(value[:10]).toordinal()
        except ValueError:
            return None
    if isinstance(value, int) and not isinstance(value, bool):
        for low, high, per_day in _EPOCH_RANGES:
            if low <= value < high:
                return 719_163 + value // per_day  # 1970-01-01 is ordinal 719163
    return None


# --- collecting -------------------------------------------------------------------------------


@dataclass
class Structure:
    walker: TakeoutWalker
    files: int = 0
    records: int = 0
    unreadable: int = 0
    too_large: int = 0
    capped: bool = False
    container_keys: set[str] = field(default_factory=set)
    csv_bom: int = 0  # files that start with a byte order mark
    csv_short: int = 0  # rows with fewer fields than the header
    csv_long: int = 0  # rows with more fields than the header
    verbs: activity.VerbTally = field(default_factory=activity.VerbTally)


@dataclass
class Findings:
    archives: int = 0
    folders: int = 0
    member_count: int = 0
    total_size: int = 0
    by_product: dict[str, Counter] = field(default_factory=dict)  # product -> ext -> files
    size_by_product: Counter = field(default_factory=Counter)
    by_item: dict[tuple[str, str], Counter] = field(default_factory=dict)
    structures: dict[tuple[str, str], Structure] = field(default_factory=dict)
    html: dict[tuple[str, str], htmlinspect.HtmlStructure] = field(default_factory=dict)
    html_printed: set[str] = field(default_factory=set)  # names printed on purpose
    local_offset: int | None = None  # minutes east of UTC, for the hours of the day
    show_products: bool = False
    show_verbs: bool = False
    at_names: Counter = field(default_factory=Counter)  # product -> file names with an @ sign
    encrypted: int = 0


def _csv_records(raw, structure: Structure):
    if raw.peek(3)[:3] == b"\xef\xbb\xbf":
        structure.csv_bom += 1
    text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
    reader = csv.reader(text)
    header = next(reader, None)
    if header is None:
        return
    for row in reader:
        if not row:
            continue
        structure.csv_short += len(row) < len(header)
        structure.csv_long += len(row) > len(header)
        yield dict(zip(header, row, strict=False))


def _tally_verb(structure: Structure, value: object) -> None:
    """Count the action verb of an activity record (a title with a header or products)."""
    if not isinstance(value, dict) or not isinstance(value.get("title"), str):
        return
    if "header" not in value and "products" not in value:
        return
    title = value["title"]
    verb, _ = activity.split_label(title)
    product = activity.product_key(value.get("header"), value.get("products"))
    structure.verbs.add(product, verb, title)


def _feed(structure: Structure, member: Member, raw, max_records: int) -> None:
    walker = structure.walker
    if member.extension == "csv":
        records = (("", row) for row in _csv_records(raw, structure))
    else:
        records = iter_records(raw)
    for key, value in records:
        if structure.records >= max_records:
            structure.capped = True
            return
        structure.records += 1
        _tally_verb(structure, value)
        if key is not None:
            if key not in structure.container_keys and len(structure.container_keys) >= (
                MAX_PLAIN_KEYS
            ):
                key = "*"  # a mapping with very many keys: one shared entry
            structure.container_keys.add(key)
        if member.extension == "csv" or key is None:
            walker.visit(value, jsonpath.element(""))
        elif isinstance(value, list):  # not reached: arrays are streamed by iter_records
            walker.visit(value, walker._child("", key))
        else:
            walker.visit(value, jsonpath.element(walker._child("", key)))


def _inspect_member(
    findings: Findings,
    archive: zipfile.ZipFile,
    member: Member,
    product: str,
    show_keys: bool,
    max_records: int,
    max_bytes: int,
) -> None:
    key = (product, member.extension)
    structure = findings.structures.get(key)
    if structure is None:
        structure = findings.structures[key] = Structure(TakeoutWalker(show_keys))
        structure.verbs.show_phrases = findings.show_verbs
    if member.size > max_bytes:
        structure.too_large += 1
        return
    structure.files += 1
    try:
        _feed(structure, member, open_member(archive, member), max_records)
    except _READ_ERRORS:
        structure.unreadable += 1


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


def _inspect_html_member(
    findings: Findings,
    archive,
    member: Member,
    product: str,
    item: str,
    show_keys: bool,
    max_records: int,
    max_bytes: int,
) -> None:
    key = (product, item)
    structure = findings.html.get(key)
    if structure is None:
        structure = findings.html[key] = htmlinspect.HtmlStructure(show_keys=show_keys)
        structure.activity.local_offset = findings.local_offset
        structure.activity.show_products = findings.show_products
        structure.activity.verbs.show_phrases = findings.show_verbs
        structure.activity.track_keys = key in DUPLICATE_ITEMS
    if member.size > max_bytes:
        structure.too_large += 1
        return
    structure.files += 1
    try:
        htmlinspect.inspect_html(
            open_member(archive, member),
            structure,
            lambda: open_member(archive, member),
            max_records,
        )
    except _READ_ERRORS:
        structure.unreadable += 1


def scan(
    exports: list[Export],
    *,
    show_keys: bool = False,
    max_records: int = DEFAULT_MAX_RECORDS,
    max_member_mb: float = DEFAULT_MAX_MEMBER_MB,
    local_offset: int | None = None,
    show_products: bool = False,
    show_verbs: bool = False,
) -> Findings:
    findings = Findings(
        local_offset=local_offset, show_products=show_products, show_verbs=show_verbs
    )
    max_bytes = int(max_member_mb * 1_000_000)
    for export in exports:
        for path in (export.parts[n] for n in sorted(export.parts)):
            with open_archive(path) as archive:
                if export.folder:
                    findings.folders += 1
                else:
                    findings.archives += 1
                for member in members(archive):
                    findings.member_count += 1
                    findings.total_size += member.size
                    product, item = products.item_of(products.top_level_parts(member.name))
                    findings.by_product.setdefault(product, Counter())[member.extension] += 1
                    findings.size_by_product[product] += member.size
                    findings.by_item.setdefault((product, item), Counter())[member.extension] += 1
                    if "@" in member.name:
                        findings.at_names[product if product in products.IDENTITY else "other"] += 1
                    if member.encrypted:
                        findings.encrypted += 1
                    elif product in products.INSPECTED and member.extension in ("json", "csv"):
                        _inspect_member(
                            findings, archive, member, product, show_keys, max_records, max_bytes
                        )
                    elif (
                        product in products.INSPECTED
                        and product not in products.IDENTITY
                        and member.extension == "html"
                    ):
                        _inspect_html_member(
                            findings,
                            archive,
                            member,
                            product,
                            item,
                            show_keys,
                            max_records,
                            max_bytes,
                        )
    return findings


# --- rendering --------------------------------------------------------------------------------


def _n(number: int) -> str:
    return f"{number:,}"


def _size(size: int) -> str:
    return f"{size / 1e9:,.1f} GB" if size >= 1e9 else f"{size / 1e6:,.1f} MB"


def _product_order(name: str) -> tuple[int, str]:
    return (name == products.OTHER, name)


def render(findings: Findings, exports: list[Export], unreadable_inputs: int) -> str:
    what = f"{_n(findings.archives)} zip files"
    if findings.folders:
        what += f" and {_n(findings.folders)} folders"
    lines = [
        f"TAKEOUT  {what} in {_n(len(exports))} exports, "
        f"{_n(findings.member_count)} members, {_size(findings.total_size)} total"
    ]
    if unreadable_inputs:
        lines.append(f"NOTE  {_n(unreadable_inputs)} given files are not readable zip archives")
    if findings.encrypted:
        lines.append(f"NOTE  {_n(findings.encrypted)} encrypted members were skipped")
    lines += ["", "EXPORTS"]
    for number, export in enumerate(exports, start=1):
        if export.folder:
            lines.append(f"  export {number}: folder")
            continue
        gap = export.missing
        missing = "no part missing" if not gap else "parts missing " + ", ".join(map(str, gap))
        lines.append(f"  export {number}: {_n(len(export.parts))} parts, {missing}")

    lines += ["", "PRODUCT  FILES  json  csv  html  mbox  other  SIZE"]
    for product in sorted(findings.by_product, key=_product_order):
        c = findings.by_product[product]
        lines.append(
            f"{product}  {_n(sum(c.values()))}  {_n(c['json'])}  {_n(c['csv'])}  "
            f"{_n(c['html'])}  {_n(c['mbox'])}  {_n(c['other'])}  "
            f"{_size(findings.size_by_product[product])}"
        )

    lines += [
        "",
        "IDENTITY  file names with an @ sign  "
        + "  ".join(
            f"{name} {_n(findings.at_names[name])}" for name in (*products.IDENTITY, "other")
        ),
    ]
    html_only = sorted(
        _item_label(product, item)
        for (product, item), c in findings.by_item.items()
        if c["html"] and not c["json"] and not c["csv"]
    )
    lines += ["", "RE-EXPORT AS JSON  (items with HTML files and no JSON or CSV)"]
    lines += [f"  {label}" for label in html_only] or ["  none"]

    for (product, extension), structure in sorted(
        findings.structures.items(), key=lambda kv: (_product_order(kv[0][0]), kv[0][1])
    ):
        lines += ["", *_render_structure(product, extension, structure)]
        more, shown = activity.verb_lines(structure.verbs)
        lines += more
        findings.html_printed |= shown
    for (product, item), html in sorted(
        findings.html.items(), key=lambda kv: (_product_order(kv[0][0]), kv[0][1])
    ):
        text, printed = htmlinspect.render_structure(_item_label(product, item), html)
        findings.html_printed |= printed
        lines += ["", *text]
    first, second = (findings.html.get(key) for key in DUPLICATE_ITEMS)
    if first is not None and second is not None:
        lines += activity.duplicate_lines(
            first.activity, second.activity, ("YouTube history", "My Activity YouTube")
        )
    if findings.show_products:
        lines.insert(0, "NOT FOR PASTING  this report shows product names from your data")
    if findings.show_verbs:
        lines.insert(0, "NOT FOR PASTING  this report shows wording from your data")
    return "\n".join(lines)


def _item_label(product: str, item: str) -> str:
    if product == products.MY_ACTIVITY:
        return f"{product} {item}" if item else product
    if item in (products.HISTORY, products.ITEM_OTHER):
        return f"{product} {item}"
    return product


def _render_structure(product: str, extension: str, s: Structure) -> list[str]:
    lines = [
        f"STRUCTURE  {product} {extension}  "
        f"({_n(s.files)} files inspected, {_n(s.records)} records)"
    ]
    if s.too_large:
        lines.append(f"SKIPPED  {_n(s.too_large)} files too large")
    if s.unreadable:
        lines.append(f"SKIPPED  {_n(s.unreadable)} files could not parse")
    if s.capped:
        lines.append(f"NOTE  first {_n(s.records)} records only")
    if extension == "csv":
        lines.append(
            f"CSV  files with a BOM {_n(s.csv_bom)}, rows shorter than the header "
            f"{_n(s.csv_short)}, rows longer than the header {_n(s.csv_long)}"
        )
    if s.walker.show_keys:
        lines.append("KEYS  shown")
    else:
        lines.append("KEYS  known field names print as is, others as <key N>")
    lines += ["", *_render_record_lists(s.walker), "", *_render_table(s.walker)]
    if s.walker.days:
        lines.append("")
        for path in sorted(s.walker.days):
            days = s.walker.days[path]
            span = max(days) - min(days) + 1
            lines.append(f"TIME  {path}  spans {_n(span)} days, {_n(len(days))} distinct days")
    return lines


# --- the guard --------------------------------------------------------------------------------


def leaked_tokens(text: str, printed_keys: set[str]) -> int:
    """Tokens that are neither deliberately printed field names nor this tool's own words.

    Unlike `ayin inspect`, short words count too: a two-letter word is as likely to be a
    piece of data as a long one.
    """
    rest = text
    for key in sorted(printed_keys, key=len, reverse=True):
        rest = re.sub(rf"(?<!\w){re.escape(key)}(?!\w)", " ", rest)
    # The one place an ISO date may print: first and last active day.
    rest = "\n".join(
        _ISO_DATE.sub(" ", line) if line.lstrip().startswith("ACTIVE DAYS") else line
        for line in rest.splitlines()
    )
    leaks = 0
    for token in _WORD.findall(rest):
        if token.isdigit():
            leaks += len(token) >= 4
        elif token.lower() not in STRICT_VOCABULARY:
            leaks += 1
    return leaks


def inspect_takeout(
    paths: list[Path],
    *,
    show_keys: bool = False,
    max_records: int = DEFAULT_MAX_RECORDS,
    max_member_mb: float = DEFAULT_MAX_MEMBER_MB,
    local_offset: str | None = None,
    show_products: bool = False,
    show_verbs: bool = False,
    labels: dict[str, str] | None = None,
) -> str:
    """The report for the given zips or folders. Raises TakeoutError.

    `local_offset` ('+01:00') converts timestamps with an explicit zone to local hours.
    """
    try:
        minutes = None if local_offset is None else activity.parse_offset(local_offset)
    except ValueError:
        raise TakeoutError("the local offset must look like +01:00") from None
    exports, unreadable = collect(paths)
    if not exports:
        raise TakeoutError("no zip archives or Takeout folders were found in the given paths")
    with activity.extra_labels(labels):
        findings = scan(
            exports,
            show_keys=show_keys,
            max_records=max_records,
            max_member_mb=max_member_mb,
            local_offset=minutes,
            show_products=show_products,
            show_verbs=show_verbs,
        )
    output = render(findings, exports, unreadable)
    printed: set[str] = set()
    for structure in findings.structures.values():
        printed |= structure.walker.printed_keys
    printed |= findings.html_printed
    leaks = leaked_tokens(output, printed)
    if leaks:
        raise TakeoutError(
            f"refused to print: {_n(leaks)} word(s) in the report could be file content. "
            "Nothing was printed; try without --show-keys."
        )
    return output

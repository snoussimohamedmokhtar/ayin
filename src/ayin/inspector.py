"""Structure-only inspection of JSON / JSON Lines exports (and ZIPs of them).

The point is to learn where things are in a file without ever showing what is in it,
so the output can be pasted anywhere. Safety rests on two layers:

1. Construction: the report is built from types, counts and fixed phrases only.
   String values are reduced to a shape hint ("url", "datetime ...") and a length
   bucket; they never reach the output. Object keys are printed only when they
   look like plain field names; anything else (dates, ids, handles, long names,
   big maps) is collapsed to `*`. `hide_keys` replaces every key by `<key N>`.
2. A check on the finished text: once the keys we deliberately print are removed,
   every word left must be one of our own fixed words, and no run of 4 or more
   digits may remain (counts are printed with thousands separators). Otherwise
   nothing is printed and the command fails.

A key that looks like an ordinary field name can still be a person's name
("Alice Martin"); that cannot be detected, which is what `hide_keys` is for.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from ayin import jsonpath
from ayin.jsonfile import (
    DEFAULT_MAX_ENTRIES,
    DEFAULT_MAX_MB,
    JsonFileError,
    parse_document,
    read_documents,
)

MAX_DEPTH = 40
MAX_PLAIN_KEYS = 50
MAX_SKIPPED_LINES_SHOWN = 20

_SAFE_KEY = re.compile(r"[A-Za-z][A-Za-z0-9 _-]{0,39}\Z")
_SAFE_NAME = re.compile(r"[A-Za-z0-9 _.\-/]{1,80}\Z")
_SHARED_PREFIX = 10  # keys sharing this many leading characters look generated
_KEY_CACHE_LIMIT = 10_000


InspectError = JsonFileError


# --- what the output may say -----------------------------------------------------------------

_T_NUMBER_EPOCH_S = "integer, epoch seconds-like"
_T_NUMBER_EPOCH_MS = "integer, epoch ms-like"
_T_NUMBER_ID = "integer, id-like"

_DT_ZONES = {"utc": " UTC", "offset": " with offset", "none": " no zone"}

_HINT_EMPTY = "empty"
_HINT_URL = "url"
_HINT_EMAIL = "email-like"
_HINT_IP = "ip-like"
_HINT_HANDLE = "handle-like"
_HINT_NUMERIC = "numeric text"
_HINT_EPOCH_S = "epoch seconds as text"
_HINT_EPOCH_MS = "epoch ms as text"
_HINT_TEXT = "text"
_HINT_DATE = "date YYYY-MM-DD"
_HINT_SLASH_DATE = "date DD/MM/YYYY or MM/DD/YYYY"
_HINT_TIME = "time HH:MM:SS"
_HINT_ISO = "iso datetime"
_HINT_SPACE_DT = "datetime YYYY-MM-DD HH:MM:SS"

_SENSITIVE_HINTS = {_HINT_URL, _HINT_EMAIL, _HINT_IP, _HINT_HANDLE}

# Every word the report can contain besides keys and numbers. The guard allows these only.
_VOCABULARY_TEXT = " ".join(
    [
        "FORMAT JSON Lines top-level object array records bytes MB",
        "ARCHIVE entries inspected skipped not JSON encrypted file",
        "KEYS shown unless collapsed use hide keys if a key might hold name hidden",
        "RECORD LISTS arrays of objects use as in a mapping none found",
        "PATH TYPE IN NULL NOTES",
        "object map array string number bool null mixed",
        "length min median max keys not shown types",
        "decimal integer epoch seconds ms like id",
        "short medium long sensitive-looking may be free text",
        "lines could parse and more nesting deeper than levels is",
        "FILE NOTE SKIPPED value",
        _HINT_EMPTY,
        _HINT_URL,
        _HINT_EMAIL,
        _HINT_IP,
        _HINT_HANDLE,
        _HINT_NUMERIC,
        _HINT_EPOCH_S,
        _HINT_EPOCH_MS,
        _HINT_TEXT,
        _HINT_DATE,
        _HINT_SLASH_DATE,
        _HINT_TIME,
        _HINT_ISO,
        _HINT_SPACE_DT,
        *_DT_ZONES.values(),
        _T_NUMBER_EPOCH_S,
        _T_NUMBER_EPOCH_MS,
        _T_NUMBER_ID,
    ]
)
_WORD = re.compile(r"\w+")
VOCABULARY = frozenset(w.lower() for w in _WORD.findall(_VOCABULARY_TEXT))


# --- recognising shapes -----------------------------------------------------------------------

_ZONE = r"(?P<zone>Z|UTC|GMT|[+-]\d{2}:?\d{2})?"
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?" + _ZONE + r"\Z")
_SPACE_DT = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}(:\d{2}(\.\d+)?)? ?" + _ZONE + r"\Z")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_SLASH_DATE = re.compile(r"\d{1,2}/\d{1,2}/\d{4}( \d{2}:\d{2}(:\d{2})?)?\Z")
_TIME = re.compile(r"\d{2}:\d{2}(:\d{2})?\Z")
_URL = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://|www\.)\S+\Z")
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+\Z")
_HANDLE = re.compile(r"@\w+\Z")
_IPV4 = re.compile(r"\d{1,3}(\.\d{1,3}){3}\Z")
_IPV6 = re.compile(r"[0-9A-Fa-f:]*:[0-9A-Fa-f:]*\Z")
_NUMERIC = re.compile(r"-?\d+(\.\d+)?\Z")


def _zone_suffix(zone: str | None) -> str:
    if not zone:
        return _DT_ZONES["none"]
    return _DT_ZONES["utc"] if zone in ("Z", "UTC", "GMT") else _DT_ZONES["offset"]


def string_hint(value: str) -> str:
    """A fixed description of what the string looks like. Never contains the string."""
    if not value:
        return _HINT_EMPTY
    for pattern, label in ((_ISO, _HINT_ISO), (_SPACE_DT, _HINT_SPACE_DT)):
        match = pattern.match(value)
        if match:
            return label + _zone_suffix(match.group("zone"))
    if _DATE.match(value):
        return _HINT_DATE
    if _SLASH_DATE.match(value):
        return _HINT_SLASH_DATE
    if _TIME.match(value):
        return _HINT_TIME
    if _URL.match(value):
        return _HINT_URL
    if _EMAIL.match(value):
        return _HINT_EMAIL
    if _HANDLE.match(value):
        return _HINT_HANDLE
    if _IPV4.match(value) or (len(value) <= 45 and _IPV6.match(value) and value.count(":") >= 2):
        return _HINT_IP
    if _NUMERIC.match(value):
        if value.isdigit() and len(value) == 10 and 10**9 <= int(value) < 2 * 10**9:
            return _HINT_EPOCH_S
        if value.isdigit() and len(value) == 13 and 10**12 <= int(value) < 2 * 10**12:
            return _HINT_EPOCH_MS
        return _HINT_NUMERIC
    return _HINT_TEXT


def length_bucket(value: str) -> str:
    n = len(value)
    return "short" if n <= 20 else "medium" if n <= 200 else "long"


def number_kind(value: int | float) -> str:
    if isinstance(value, float):
        return "decimal"
    a = abs(value)
    if 10**9 <= a < 2 * 10**9:
        return _T_NUMBER_EPOCH_S
    if 10**12 <= a < 2 * 10**12:
        return _T_NUMBER_EPOCH_MS
    if a >= 10**15:
        return _T_NUMBER_ID
    return "integer"


# --- which keys may be shown ------------------------------------------------------------------


def key_is_plain(key: str) -> bool:
    """True if the key looks like a field name rather than data (a name, date, id, ...)."""
    if not _SAFE_KEY.match(key):
        return False
    if key.count(" ") >= 3:  # "Chat History with Alice"
        return False
    return sum(ch.isdigit() for ch in key) < 3  # years, ids, hashes


def _shared_prefix_run(keys: list[str]) -> bool:
    """Three or more neighbouring keys sharing a long prefix: generated names."""
    ordered = sorted(keys)
    run = 1
    for a, b in zip(ordered, ordered[1:], strict=False):
        prefix = 0
        for x, y in zip(a, b, strict=False):
            if x != y:
                break
            prefix += 1
        run = run + 1 if prefix >= _SHARED_PREFIX else 1
        if run >= 3:
            return True
    return False


def collapse_keys(keys: list[str]) -> bool:
    """Whether an object's keys must be hidden and the object treated as a map."""
    if len(keys) > MAX_PLAIN_KEYS:
        return True
    if not all(key_is_plain(k) for k in keys):
        return True
    return len(keys) >= 3 and _shared_prefix_run(keys)


# --- walking the data -------------------------------------------------------------------------


@dataclass
class PathStat:
    count: int = 0
    types: Counter[str] = field(default_factory=Counter)
    array_lengths: list[int] = field(default_factory=list)
    map_sizes: list[int] = field(default_factory=list)
    hints: Counter[str] = field(default_factory=Counter)
    lengths: Counter[str] = field(default_factory=Counter)
    number_kinds: Counter[str] = field(default_factory=Counter)


class Walker:
    def __init__(self, hide_keys: bool) -> None:
        self.hide_keys = hide_keys
        self.stats: dict[str, PathStat] = {}
        self.printed_keys: set[str] = set()
        self.truncated = False
        self._labels: dict[str, str] = {}
        self._segments: dict[str, str] = {}
        self._children: dict[tuple[str, str], str] = {}
        self._decisions: dict[tuple[str, ...], bool] = {}

    def _segment(self, key: str) -> str:
        found = self._segments.get(key)
        if found is None:
            if self.hide_keys:
                found = self._labels.setdefault(key, f"<key {len(self._labels) + 1}>")
            else:
                found = jsonpath.quote_key(key)
                self.printed_keys.add(key)
            self._segments[key] = found
        return found

    def _child(self, parent: str, key: str) -> str:
        path = self._children.get((parent, key))
        if path is None:
            path = self._children[(parent, key)] = jsonpath.join(parent, self._segment(key))
        return path

    def _collapse(self, keys: list[str]) -> bool:
        if len(keys) > MAX_PLAIN_KEYS:
            return True
        token = tuple(keys)
        decision = self._decisions.get(token)
        if decision is None:
            decision = collapse_keys(keys)
            if len(self._decisions) < _KEY_CACHE_LIMIT:
                self._decisions[token] = decision
        return decision

    def visit(self, value: object, path: str, depth: int = 0) -> None:
        stat = self.stats.get(path)
        if stat is None:
            stat = self.stats[path] = PathStat()
        stat.count += 1
        if value is None:
            stat.types["null"] += 1
        elif isinstance(value, bool):
            stat.types["bool"] += 1
        elif isinstance(value, int | float):
            stat.types["number"] += 1
            stat.number_kinds[number_kind(value)] += 1
        elif isinstance(value, str):
            stat.types["string"] += 1
            stat.hints[string_hint(value)] += 1
            if value:
                stat.lengths[length_bucket(value)] += 1
        elif isinstance(value, list):
            stat.types["array"] += 1
            stat.array_lengths.append(len(value))
            if depth >= MAX_DEPTH:
                self.truncated = True
                return
            child = jsonpath.element(path)
            for item in value:
                self.visit(item, child, depth + 1)
        elif isinstance(value, dict):
            keys = list(value)
            collapsed = self._collapse(keys)
            stat.types["map" if collapsed else "object"] += 1
            if collapsed:
                stat.map_sizes.append(len(keys))
            if depth >= MAX_DEPTH:
                self.truncated = True
                return
            if collapsed:
                child = jsonpath.join(path, jsonpath.ANY)
                for item in value.values():
                    self.visit(item, child, depth + 1)
            else:
                for key, item in value.items():
                    self.visit(item, self._child(path, key), depth + 1)


# --- rendering --------------------------------------------------------------------------------


def _n(number: int) -> str:
    return f"{number:,}"


def _spread(label: str, values: list[int]) -> str:
    low, high = min(values), max(values)
    if low == high:
        return f"{label} {_n(low)}"
    middle = int(statistics.median(values))
    return f"{label} min {_n(low)} / median {_n(middle)} / max {_n(high)}"


def _shares(counter: Counter[str]) -> str:
    total = sum(counter.values())
    items = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
    if len(items) == 1:
        return items[0][0]
    return ", ".join(f"{name} ({max(1, round(100 * n / total))}%)" for name, n in items[:4])


def _row(path: str, stat: PathStat) -> tuple[str, str, str, str, str]:
    nulls = stat.types["null"]
    kinds = sorted(t for t in stat.types if t != "null")
    notes: list[str] = []
    if not kinds:
        type_name = "null"
    elif len(kinds) == 1:
        type_name = kinds[0]
    else:
        type_name = "mixed"
        notes.append("types " + " / ".join(kinds))
    if stat.array_lengths:
        notes.append(_spread("length", stat.array_lengths))
    if stat.map_sizes:
        notes.append(_spread("keys", stat.map_sizes) + " collapsed, keys not shown")
    if stat.hints:
        notes.append(_shares(stat.hints))
        if stat.lengths:
            notes.append(_shares(stat.lengths))
        if _SENSITIVE_HINTS & set(stat.hints):
            notes.append("! sensitive-looking")
        if stat.lengths["long"]:
            notes.append("! may be free text")
    if stat.number_kinds:
        notes.append(_shares(stat.number_kinds))
    return path, type_name, _n(stat.count), _n(nulls), ", ".join(notes)


def _render_table(walker: Walker) -> list[str]:
    rows = [("PATH", "TYPE", "IN", "NULL", "NOTES")]
    rows += [_row(p, s) for p, s in walker.stats.items() if p]
    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    lines = []
    for r in rows:
        cells = [r[0].ljust(widths[0]), r[1].ljust(widths[1])]
        cells += [r[2].rjust(widths[2]), r[3].rjust(widths[3])]
        lines.append(("  ".join(cells) + "  " + r[4]).rstrip())
    return lines


def _render_record_lists(walker: Walker) -> list[str]:
    found = [
        (p, s.count)
        for p, s in walker.stats.items()
        if p.endswith(jsonpath.ELEMENT) and (s.types["object"] or s.types["map"])
    ]
    lines = ["RECORD LISTS  (arrays of objects; use the path as records in a mapping)"]
    lines += [f"  {p}  {_n(n)} records" for p, n in found] or ["  none found"]
    return lines


def render(
    root: object, kind: str, skipped_lines: list[int], hide_keys: bool = False
) -> tuple[str, set[str]]:
    """The report for one parsed document, and the keys it deliberately printed."""
    walker = Walker(hide_keys)
    walker.visit(root, "")
    if isinstance(root, list):
        shape = f"top-level array, {_n(len(root))} records"
    else:
        shape = "top-level object" if isinstance(root, dict) else "top-level value"
    if kind == "JSON Lines":
        shape = f"{_n(len(root))} records" if isinstance(root, list) else shape
    lines = [f"FORMAT  {kind}, {shape}"]
    lines.append(
        "KEYS  hidden"
        if hide_keys
        else "KEYS  shown unless collapsed; use hide keys if a key might hold a name"
    )
    if skipped_lines:
        shown = ", ".join(_n(n) for n in skipped_lines[:MAX_SKIPPED_LINES_SHOWN])
        more = len(skipped_lines) - MAX_SKIPPED_LINES_SHOWN
        tail = f", and {_n(more)} more" if more > 0 else ""
        lines.append(f"SKIPPED  {_n(len(skipped_lines))} lines could not parse: {shown}{tail}")
    if walker.truncated:
        lines.append(f"NOTE  nesting deeper than {MAX_DEPTH} levels is not shown")
    lines += ["", *_render_record_lists(walker), "", *_render_table(walker)]
    return "\n".join(lines), walker.printed_keys


# --- the guard --------------------------------------------------------------------------------


def leaked_tokens(text: str, printed_keys: set[str]) -> int:
    """How many tokens of `text` are neither deliberately printed keys nor our own words."""
    rest = text
    for key in sorted(printed_keys, key=len, reverse=True):
        # whole words only: a key like "a" must not eat the letters of our own words
        rest = re.sub(rf"(?<!\w){re.escape(key)}(?!\w)", " ", rest)
    leaks = 0
    for token in _WORD.findall(rest):
        if token.isdigit():
            leaks += len(token) >= 4
        elif len(token) >= 4 and token.lower() not in VOCABULARY:
            leaks += 1
    return leaks


# --- reading files ----------------------------------------------------------------------------


def _safe_label(name: str, number: int, used: set[str]) -> str:
    if _SAFE_NAME.match(name) and sum(ch.isdigit() for ch in name) < 3:
        used.add(name)
        return name
    return f"<file {number}>"


def inspect_file(
    path: Path,
    hide_keys: bool = False,
    max_mb: float = DEFAULT_MAX_MB,
    max_entries: int = DEFAULT_MAX_ENTRIES,
) -> str:
    """The structure report for a JSON, JSONL or ZIP file. Raises InspectError."""
    is_zip, documents = read_documents(path, max_mb, max_entries)
    printed: set[str] = set()
    sections: list[str] = []
    facts: dict[str, int] = {}
    for number, (name, data, shared) in enumerate(documents, start=1):
        facts = shared
        body, keys = render(*parse_document(data), hide_keys=hide_keys)
        printed |= keys
        if is_zip:
            sections.append(f"FILE  {_safe_label(name, number, printed)}\n{body}")
        else:
            sections.append(body)
    if is_zip:
        if not sections:
            raise InspectError("the archive holds no JSON files")
        summary = (
            f"ARCHIVE  {_n(facts['entries'])} entries, "
            f"{_n(facts['inspected'])} inspected, "
            f"{_n(facts['skipped'])} skipped (not JSON)"
        )
        if facts["encrypted"]:
            summary += f", {_n(facts['encrypted'])} encrypted"
        sections.insert(0, summary)
    output = "\n\n".join(sections)
    leaks = leaked_tokens(output, printed)
    if leaks:
        raise InspectError(
            f"refused to print: {_n(leaks)} token(s) in the report could be file content. "
            "Nothing was printed; try --hide-keys."
        )
    return output

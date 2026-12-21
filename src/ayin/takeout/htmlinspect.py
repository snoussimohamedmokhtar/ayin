"""The structure of Takeout HTML files, described without showing any of their content.

Takeout's HTML activity pages are long lists of identical records. The inspector finds the
repeating element that holds one record (the shallowest repeated element in which about half of
the occurrences contain exactly one date), then describes one record's shape: the element paths
below it, how many records have each part, how often it is empty, and what each text is like
(date, url, number, short / medium / long text), never the text itself.

What may be printed: tag names from the standard HTML list, class and attribute names from a
short list of Google's own (anything else is `<key N>` unless `--show-keys`), counts, kinds of
text, shapes of dates (see dateshape.py) and numbers of distinct values (capped at 50). Never a
text, an `href`, a title, or a host. The finished report is checked once more by the guard in
inspect.py.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from ayin.inspector import key_is_plain, length_bucket, string_hint
from ayin.takeout import activity
from ayin.takeout.activity import ActivityStats
from ayin.takeout.dateshape import ZONES, DateShape, date_shape
from ayin.takeout.htmlstream import iter_events

MIN_REPEAT = 3  # a record container occurs at least this often
MIN_DATE_SHARE = 0.5  # of its occurrences, this share holds a date
MAX_DATES_PER_RECORD = 3.5  # a title or a caption may look like a date too
MAX_PATHS = 5000  # distinct element paths remembered while looking for the container
DISTINCT_CAP = 50
_NBSP = dict.fromkeys([0xA0, 0x202F, 0x2009, 0x2007, 0x200A], " ")

KNOWN_TAGS = frozenset(
    "html head body title meta link div span p a b i u s em strong br hr img ul ol li table thead"
    " tbody tfoot tr td th caption col colgroup h1 h2 h3 h4 h5 h6 section article aside header"
    " footer nav main button form input label select option textarea pre code blockquote small"
    " sub sup center font style script iframe svg path g video audio source figure figcaption dl"
    " dt dd abbr cite time mark details summary".split()
)
KNOWN_ATTRIBUTES = frozenset(
    "href src class id style lang dir title alt name content rel target charset http-equiv type"
    " width height colspan rowspan role value for".split()
)
KNOWN_CLASSES = frozenset(
    "outer-cell content-cell header-cell caption-cell mdl-grid mdl-cell".split()
)
_GOOGLE_CLASS = re.compile(r"mdl-[a-z0-9-]+")

Path = tuple  # of (tag, classes) segments

# The words (besides names from the fixed lists) that the HTML part of a report may print.
VOCABULARY_TEXT = " ".join(
    [
        "STRUCTURE html RECORD PART IN TOTAL EMPTY KIND element DATES texts SHAPE LANGUAGE ZONE",
        "AMBIGUOUS CLOCK NUMERIC DATE ORDER SPAN RECORDS WITHOUT A RECOGNISED date distinct",
        "MON D N H YYYY MM SS AMPM English French Arabic or no month name offset unknown none",
        "12 24 hour day first month with repeating found tag key shown known print as is others",
        " ".join(ZONES),
    ]
)


def _segment(tag: str, attrs: list[tuple[str, str | None]]) -> tuple[str, tuple[str, ...]]:
    classes = ()
    for name, value in attrs:
        if name == "class" and value:
            classes = tuple(value.split())
    return tag, classes


def normalise_text(text: str) -> str:
    return " ".join(text.translate(_NBSP).split())


# --- pass 1: find the repeating record ----------------------------------------------------------


@dataclass
class _PathCount:
    elements: int = 0
    with_date: int = 0
    dates: int = 0


def survey(events) -> dict[Path, _PathCount]:
    """Per element path: how many elements, how many contain a date, how many dates in all."""
    counts: dict[Path, _PathCount] = {}
    stack: list[list] = []  # [path, dates inside so far]
    for event in events:
        kind = event[0]
        if kind == "start":
            parent = stack[-1][0] if stack else ()
            stack.append([(*parent, _segment(event[1], event[2])), 0])
        elif kind == "text":
            if stack and date_shape(normalise_text(event[1])) is not None:
                stack[-1][1] += 1
        elif stack:
            path, dates = stack.pop()
            entry = counts.get(path)
            if entry is None and len(counts) < MAX_PATHS:
                entry = counts[path] = _PathCount()
            if entry is not None:
                entry.elements += 1
                if dates:
                    entry.with_date += 1
                    entry.dates += dates
            if stack:
                stack[-1][1] += dates
    return counts


def choose_container(counts: dict[Path, _PathCount]) -> Path | None:
    """The shallowest path that repeats, usually holds one date, and holds one per record."""
    candidates = [
        (len(path), -c.elements, repr(path), path)
        for path, c in counts.items()
        if c.elements >= MIN_REPEAT
        and c.with_date / c.elements >= MIN_DATE_SHARE
        and c.dates / c.with_date <= MAX_DATES_PER_RECORD
    ]
    return min(candidates)[3] if candidates else None


# --- pass 2: describe one record ----------------------------------------------------------------


@dataclass
class Attribute:
    count: int = 0
    kinds: Counter = field(default_factory=Counter)
    distinct: set = field(default_factory=set)


@dataclass
class Part:
    is_text: bool
    records: int = 0
    total: int = 0
    empty: int = 0
    kinds: Counter = field(default_factory=Counter)
    distinct: set = field(default_factory=set)
    attributes: dict[str, Attribute] = field(default_factory=dict)


@dataclass
class DateStats:
    texts: int = 0
    shapes: Counter = field(default_factory=Counter)
    languages: Counter = field(default_factory=Counter)
    zones: Counter = field(default_factory=Counter)
    clocks: Counter = field(default_factory=Counter)
    orders: Counter = field(default_factory=Counter)
    days: set = field(default_factory=set)

    def add(self, shape: DateShape) -> None:
        self.texts += 1
        self.shapes[shape.pattern] += 1
        self.languages[shape.language or "no month name"] += 1
        self.zones[shape.zone] += 1
        self.clocks[shape.clock] += 1
        if shape.order:
            self.orders[shape.order] += 1
        if shape.day is not None:
            self.days.add(shape.day)


@dataclass
class HtmlStructure:
    files: int = 0
    records: int = 0
    unreadable: int = 0
    too_large: int = 0
    no_container: int = 0
    capped: bool = False
    containers: Counter = field(default_factory=Counter)  # path -> records
    parts: dict[tuple, Part] = field(default_factory=dict)  # (is_text, relative path, index)
    dates: dict[tuple, DateStats] = field(default_factory=dict)
    records_without_date: int = 0
    show_keys: bool = False
    activity: ActivityStats = field(default_factory=ActivityStats)


def _remember(distinct: set, value: str) -> None:
    if len(distinct) <= DISTINCT_CAP:
        distinct.add(hash(value))


def _kind_of(text: str) -> str:
    return f"{string_hint(text)}, {length_bucket(text)}"


def _is_container(path: Path, tags: tuple[str, ...], primary: str | None) -> bool:
    """Same tags all the way down and the same first class: other classes may vary by record."""
    if len(path) != len(tags) or any(seg[0] != tag for seg, tag in zip(path, tags, strict=True)):
        return False
    return primary is None or primary in path[-1][1]


def describe(events, container: Path, structure: HtmlStructure, max_records: int) -> None:
    """Add the records below `container` to `structure`."""
    depth = len(container)
    tags = tuple(tag for tag, _ in container)
    primary = container[-1][1][0] if container[-1][1] else None
    stack: list[dict] = []  # frames of open elements: path, relative path, text count, has text
    seen: set[tuple] = set()
    has_date = False
    in_record = False

    def part(key: tuple, is_text: bool) -> Part:
        found = structure.parts.get(key)
        if found is None:
            found = structure.parts[key] = Part(is_text)
        seen.add(key)
        return found

    for event in events:
        kind = event[0]
        if kind == "start":
            parent = stack[-1]["path"] if stack else ()
            path = (*parent, _segment(event[1], event[2]))
            frame = {"path": path, "texts": 0, "has_text": False, "starts": False}
            if not in_record and _is_container(path, tags, primary):
                if structure.records >= max_records:
                    structure.capped = True
                    return
                in_record, has_date, frame["starts"] = True, False, True
                seen.clear()
                structure.containers[container] += 1
            stack.append(frame)
            if in_record:
                relative = path[depth:]
                entry = part((False, relative, 0), False)
                entry.total += 1
                for name, value in event[2]:
                    if name == "class":
                        continue
                    attribute = entry.attributes.setdefault(name, Attribute())
                    attribute.count += 1
                    attribute.kinds[_kind_of(value) if value else "empty"] += 1
                    _remember(attribute.distinct, value or "")
        elif kind == "text":
            text = normalise_text(event[1])
            if not text or not stack:
                continue
            frame = stack[-1]
            for outer in stack:
                outer["has_text"] = True
            if not in_record:
                continue
            index, frame["texts"] = frame["texts"], frame["texts"] + 1
            key = (True, frame["path"][depth:], index)
            entry = part(key, True)
            entry.total += 1
            _remember(entry.distinct, text)
            shape = date_shape(text)
            if shape is not None:
                entry.kinds["date"] += 1
                structure.dates.setdefault(key, DateStats()).add(shape)
                has_date = True
            else:
                entry.kinds[_kind_of(text)] += 1
        elif stack:
            frame = stack.pop()
            if in_record:
                entry = structure.parts[(False, frame["path"][depth:], 0)]
                entry.empty += not frame["has_text"]
            if frame["starts"]:
                in_record = False
                structure.records += 1
                structure.records_without_date += not has_date
                for key in seen:
                    structure.parts[key].records += 1


def collect_activity(events, container: Path, stats: ActivityStats, max_records: int) -> None:
    """Label, product and timestamp of each record: a third, light pass."""
    tags = tuple(tag for tag, _ in container)
    primary = container[-1][1][0] if container[-1][1] else None
    stack: list[dict] = []
    record: dict | None = None
    for event in events:
        kind = event[0]
        if kind == "start":
            parent = stack[-1]["path"] if stack else ()
            path = (*parent, _segment(event[1], event[2]))
            frame = {"path": path, "tag": event[1], "start": False, "cell": False}
            classes = path[-1][1]
            if record is None and _is_container(path, tags, primary):
                if stats.records >= max_records:
                    return
                record = {
                    "label": None, "product": None, "after_b": False, "dates": [],
                    "seen_content": False, "cell": None, "link": None,
                }
                frame["start"] = True
            elif record is not None and record["cell"] is None and "content-cell" in classes:
                caption = any("caption" in name for name in classes)
                record["cell"] = "caption" if caption else (
                    "other" if record["seen_content"] else "content"
                )
                record["seen_content"] = record["seen_content"] or not caption
                frame["cell"] = True
            if (
                record is not None
                and record["cell"] == "content"
                and event[1] == "a"
                and record["link"] is None
            ):
                record["link"] = next((v for n, v in event[2] if n == "href" and v), None)
            stack.append(frame)
        elif kind == "text":
            text = normalise_text(event[1])
            if not text or record is None:
                continue
            if record["cell"] == "content":
                if record["label"] is None:
                    record["label"] = text
                shape = date_shape(text)
                if shape is not None and shape.clock != "none":
                    record["dates"].append(shape)
            elif record["cell"] == "caption":
                if any(f["tag"] in ("b", "strong") for f in stack):
                    record["after_b"] = True
                elif record["after_b"] and record["product"] is None:
                    record["product"] = text
        elif stack:
            frame = stack.pop()
            if frame["cell"] and record is not None:
                record["cell"] = None
            if frame["start"] and record is not None:
                label = record["label"]
                if label is not None and date_shape(label) is not None:
                    label = None
                stats.add_record(
                    label=label,
                    product=record["product"],
                    dates=record["dates"],
                    has_cell=record["seen_content"],
                    link=record["link"],
                )
                record = None


def inspect_html(raw, structure: HtmlStructure, reopen, max_records: int) -> None:
    """Two passes over one file: find the record, then describe it. `reopen()` gives the bytes."""
    counts = survey(iter_events(raw))
    container = choose_container(counts)
    if container is None:
        structure.no_container += 1
        return
    describe(iter_events(reopen()), container, structure, max_records)
    collect_activity(iter_events(reopen()), container, structure.activity, max_records)


# --- rendering ----------------------------------------------------------------------------------


class Namer:
    """Turns raw tag, class and attribute names into what may be printed."""

    def __init__(self, show_keys: bool) -> None:
        self.show_keys = show_keys
        self.printed: set[str] = set()
        self._labels: dict[tuple[str, str], str] = {}

    def _label(self, family: str, name: str) -> str:
        key = (family, name)
        if key not in self._labels:
            count = sum(1 for k in self._labels if k[0] == family) + 1
            self._labels[key] = f"<{family} {count}>"
        return self._labels[key]

    def tag(self, name: str) -> str:
        if name in KNOWN_TAGS or (self.show_keys and key_is_plain(name)):
            self.printed.add(name)
            return name
        return self._label("tag", name)

    def klass(self, name: str) -> str:
        if (
            name in KNOWN_CLASSES
            or _GOOGLE_CLASS.fullmatch(name)
            or (self.show_keys and key_is_plain(name))
        ):
            self.printed.add(name)
            return name
        return self._label("key", name)

    def attribute(self, name: str) -> str:
        if name in KNOWN_ATTRIBUTES or (self.show_keys and key_is_plain(name)):
            self.printed.add(name)
            return name
        return self._label("key", name)

    def segment(self, segment: tuple) -> str:
        tag, classes = segment
        return ".".join([self.tag(tag), *(self.klass(c) for c in classes)])

    def path(self, path: tuple) -> str:
        """`tag.class.class > tag...`; the whole path, for the record container."""
        return " > ".join(self.segment(s) for s in path) if path else "(record)"


def _indent(relative: tuple) -> str:
    return "  " * max(len(relative) - 1, 0)


def _row_name(namer: Namer, relative: tuple, index: int, is_text: bool) -> str:
    """One row of the tree: an element indented by its depth, a text as `#k` below its element."""
    if is_text:
        return f"{_indent(relative)}  #{index}"
    return _indent(relative) + (namer.segment(relative[-1]) if relative else "(record)")


def _n(number: int) -> str:
    return f"{number:,}"


def _kinds_text(kinds: Counter) -> str:
    total = sum(kinds.values())
    ordered = sorted(kinds.items(), key=lambda kv: (-kv[1], kv[0]))
    if len(ordered) == 1:
        return ordered[0][0]
    return ", ".join(f"{k} {round(100 * n / total)}%" for k, n in ordered[:4])


def _distinct_text(distinct: set) -> str:
    return (
        f"distinct {DISTINCT_CAP}+" if len(distinct) > DISTINCT_CAP else f"distinct {len(distinct)}"
    )


def render_structure(label: str, s: HtmlStructure) -> tuple[list[str], set[str]]:
    """(lines, field names printed deliberately). `label` is a product label from the fixed list."""
    namer = Namer(s.show_keys)
    lines = [f"STRUCTURE  {label} html  ({_n(s.files)} files inspected, {_n(s.records)} records)"]
    if s.too_large:
        lines.append(f"SKIPPED  {_n(s.too_large)} files too large")
    if s.unreadable:
        lines.append(f"SKIPPED  {_n(s.unreadable)} files could not parse")
    if s.no_container:
        lines.append(f"SKIPPED  {_n(s.no_container)} files with no repeating record found")
    if s.capped:
        lines.append(f"NOTE  first {_n(s.records)} records only")
    lines.append(
        "KEYS  shown" if s.show_keys else "KEYS  known names print as is, others as <key N>"
    )
    for container, records in sorted(s.containers.items(), key=lambda kv: (-kv[1], repr(kv[0]))):
        lines.append(f"RECORD  {namer.path(container)}  ({_n(records)} records)")
    if not s.parts:
        return lines, namer.printed
    lines += ["", "PART  IN  TOTAL  EMPTY  KIND"]
    for key, part in s.parts.items():
        is_text, relative, index = key
        name = _row_name(namer, relative, index, is_text)
        if is_text:
            kind = f"{_kinds_text(part.kinds)}, {_distinct_text(part.distinct)}"
            empty = "-"
        else:
            kind = "element"
            empty = _n(part.empty)
        lines.append(f"{name}  {_n(part.records)}  {_n(part.total)}  {empty}  {kind}")
        for attr, stats in part.attributes.items():
            lines.append(
                f"{_indent(relative)}  @{namer.attribute(attr)}  {_n(stats.count)}  "
                f"{_kinds_text(stats.kinds)}, {_distinct_text(stats.distinct)}"
            )
    for key, stats in s.dates.items():
        lines += ["", *_render_dates(namer, key, stats)]
    lines += ["", f"RECORDS WITHOUT A RECOGNISED DATE  {_n(s.records_without_date)}"]
    more, shown = activity.render(s.activity)
    return [*lines, *more], namer.printed | shown


def _counts_text(counter: Counter) -> str:
    return "  ".join(
        f"{k} {_n(n)}" for k, n in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
    )


def _render_dates(namer: Namer, key: tuple, stats: DateStats) -> list[str]:
    _, relative, index = key
    owner = namer.segment(relative[-1]) if relative else "(record)"
    lines = [f"DATES  {owner} #{index}  ({_n(stats.texts)} texts)"]
    for pattern, n in sorted(stats.shapes.items(), key=lambda kv: (-kv[1], kv[0])):
        lines.append(f"  SHAPE  {pattern}  {_n(n)}")
    lines.append(f"  LANGUAGE  {_counts_text(stats.languages)}")
    lines.append(f"  ZONE  {_counts_text(stats.zones)}")
    ambiguous = {z: n for z, n in stats.zones.items() if z in ZONES and ZONES[z][1]}
    if ambiguous:
        lines.append(f"  AMBIGUOUS ZONE  {_counts_text(Counter(ambiguous))}")
    lines.append(f"  CLOCK  {_counts_text(stats.clocks)}")
    if stats.orders:
        lines.append(f"  NUMERIC DATE ORDER  {_counts_text(stats.orders)}")
    if stats.days:
        span = max(stats.days) - min(stats.days) + 1
        lines.append(f"  SPAN  {_n(span)} days, {_n(len(stats.days))} distinct days")
    return lines

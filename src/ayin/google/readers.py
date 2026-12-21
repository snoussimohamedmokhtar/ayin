"""Readers for Google activity in JSON and HTML, producing one common record.

The two formats of the same export give the same `Raw` values (verb, product, title text, link,
channel, time to the second in UTC), so that everything after the readers is format-blind.
Records are streamed one at a time. Nothing read here is printed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import BinaryIO

from ayin.google import times
from ayin.takeout import activity
from ayin.takeout.dateshape import DateShape, date_shape, strip_marks
from ayin.takeout.htmlinspect import (
    _is_container,
    _segment,
    choose_container,
    normalise_text,
    survey,
)
from ayin.takeout.htmlstream import iter_events
from ayin.takeout.jsonstream import iter_records

ACTIVITY = "activity"
CHROME = "chrome"
BAD_RECORD = "bad record"
MAX_TITLE = 2000

_ADS_WORDS = ("google ads", "annonces google", "إعلانات google", "اعلانات google")


@dataclass
class Raw:
    fmt: str  # "json" or "html"
    kind: str  # ACTIVITY or CHROME
    line: int  # record number within its file
    product: str | None = None  # canonical English name, None when not in the table
    verb: str | None = None
    title: str = ""  # the text after the verb
    url: str | None = None
    channel: str | None = None
    from_ads: bool = False
    utc: datetime | None = None
    how: str = ""  # times.EXACT, times.GUESSED, or the reason there is no time
    has_seconds: bool = True
    problem: str | None = None
    origin: str = ""  # the zip (or folder) the record came from
    digest: str = ""  # content hash of that zip, for the import batch


def is_ads_text(text: str) -> bool:
    folded = strip_marks(text)
    return any(strip_marks(word) in folded for word in _ADS_WORDS)


def _string(value: object, limit: int = MAX_TITLE) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _product_of(header: object, products: object) -> str | None:
    candidates = [header] if isinstance(header, str) else []
    if isinstance(products, list):
        candidates += [p for p in products if isinstance(p, str)]
    for candidate in candidates:
        found = activity.match_product(candidate)
        if found:
            return found
    return None


# --- JSON -------------------------------------------------------------------------------


def json_activity(record: object, line: int) -> Raw:
    """One record of MyActivity.json, watch-history.json or search-history.json."""
    if not isinstance(record, dict):
        return Raw("json", ACTIVITY, line, problem=BAD_RECORD)
    verb, title = activity.split_label(_string(record.get("title")))
    subtitles = record.get("subtitles")
    channel = None
    if isinstance(subtitles, list) and subtitles and isinstance(subtitles[0], dict):
        channel = _string(subtitles[0].get("name")) or None
    details = record.get("details")
    ads = isinstance(details, list) and any(
        isinstance(d, dict) and is_ads_text(_string(d.get("name"))) for d in details
    )
    moment = times.json_time(record.get("time"))
    return Raw(
        "json",
        ACTIVITY,
        line,
        product=_product_of(record.get("header"), record.get("products")),
        verb=verb,
        title=title,
        url=_string(record.get("titleUrl")) or None,
        channel=channel,
        from_ads=ads,
        utc=moment,
        how=times.EXACT if moment else times.NO_TIME,
        has_seconds=True,
    )


def json_chrome(record: object, line: int) -> Raw:
    """One record of Chrome's History.json (the "Browser History" list)."""
    if not isinstance(record, dict):
        return Raw("json", CHROME, line, problem=BAD_RECORD)
    moment = times.epoch_micro_time(record.get("time_usec"))
    return Raw(
        "json",
        CHROME,
        line,
        product="Chrome",
        verb="Visited",
        title=_string(record.get("title")),
        url=_string(record.get("url")) or None,
        utc=moment,
        how=times.EXACT if moment else times.NO_TIME,
    )


def read_json(raw: BinaryIO, kind: str) -> Iterator[Raw]:
    """Records of one JSON file. Raises JsonStreamError when the file is not valid JSON."""
    make = json_chrome if kind == CHROME else json_activity
    for number, (key, record) in enumerate(iter_records(raw), 1):
        if kind == CHROME and key != "Browser History":
            continue
        yield make(record, number)


# --- HTML -------------------------------------------------------------------------------


@dataclass
class _Record:
    texts: list[str]
    links: list[tuple[str, str]]  # (href, text) of the links of the first content cell
    dates: list[DateShape]
    product: str | None
    after_bold: bool
    caption: list[str]
    seen_content: bool = False
    cell: str | None = None
    open_link: list[str] | None = None


def _finish(record: _Record, line: int, policy: times.ZonePolicy) -> Raw:
    first = record.texts[0] if record.texts else ""
    verb, title = activity.split_label(first)
    if verb and not title and record.links:
        title = record.links[0][1]
    link = record.links[0] if record.links else ("", "")
    channel = record.links[1][1] if len(record.links) > 1 else None
    raw = Raw(
        "html",
        ACTIVITY,
        line,
        product=activity.match_product(record.product) if record.product else None,
        verb=verb,
        title=title[:MAX_TITLE],
        url=link[0] or None,
        channel=channel or None,
        from_ads=any(is_ads_text(text) for text in record.caption),
    )
    if not record.dates:
        raw.how = times.NO_TIME
        return raw
    shape = record.dates[-1]
    raw.utc, raw.how = times.html_time(shape, policy)
    raw.has_seconds = shape.second is not None
    return raw


def read_html(
    open_raw: Callable[[], BinaryIO], policy: times.ZonePolicy, max_records: int = 10**9
) -> Iterator[Raw]:
    """Records of one MyActivity.html page: found by structure, read cell by cell.

    The record is the repeating element that holds about one date; its first content cell
    holds the action label, the link and the time, its caption cell the product and details.
    Two streaming passes; `open_raw()` is called once for each.
    """
    with open_raw() as first_pass:
        container = choose_container(survey(iter_events(first_pass)))
    if container is None:
        return
    tags = tuple(tag for tag, _ in container)
    primary = container[-1][1][0] if container[-1][1] else None
    stack: list[dict] = []
    record: _Record | None = None
    number = 0
    with open_raw() as second_pass:
        for event in iter_events(second_pass):
            kind = event[0]
            if kind == "start":
                parent = stack[-1]["path"] if stack else ()
                path = (*parent, _segment(event[1], event[2]))
                classes = path[-1][1]
                frame = {"path": path, "tag": event[1], "start": False, "cell": False}
                if record is None and _is_container(path, tags, primary):
                    record = _Record([], [], [], None, False, [])
                    frame["start"] = True
                elif record is not None and record.cell is None and "content-cell" in classes:
                    caption = any("caption" in name for name in classes)
                    record.cell = (
                        "caption" if caption else "other" if record.seen_content else "content"
                    )
                    record.seen_content = record.seen_content or not caption
                    frame["cell"] = True
                if record is not None and record.cell == "content" and event[1] == "a":
                    href = next((v for n, v in event[2] if n == "href" and v), "")
                    record.open_link = [href, ""]
                stack.append(frame)
            elif kind == "text":
                text = normalise_text(event[1])
                if not text or record is None:
                    continue
                if record.cell == "content":
                    if record.open_link is not None:
                        record.open_link[1] = f"{record.open_link[1]} {text}".strip()
                    else:
                        record.texts.append(text)
                    shape = date_shape(text)
                    if shape is not None and shape.clock != "none":
                        record.dates.append(shape)
                elif record.cell == "caption":
                    record.caption.append(text)
                    if any(f["tag"] in ("b", "strong") for f in stack):
                        record.after_bold = True
                    elif record.after_bold and record.product is None:
                        record.product = text
            elif stack:
                frame = stack.pop()
                if frame["tag"] == "a" and record is not None and record.open_link is not None:
                    if record.cell == "content":
                        record.links.append((record.open_link[0], record.open_link[1]))
                    record.open_link = None
                if frame["cell"] and record is not None:
                    record.cell = None
                if frame["start"] and record is not None:
                    number += 1
                    yield _finish(record, number, policy)
                    record = None
                    if number >= max_records:
                        return

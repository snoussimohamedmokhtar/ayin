"""A streaming, bounded-memory HTML reader built on the standard library.

It turns a byte stream into a flat sequence of events: ("start", tag, attrs), ("end", tag) and
("text", text). It never fetches anything: no `href`, `src` or other reference is followed, no
script is run (the text of `<script>` and `<style>` is dropped), and no network is touched.

The tree is repaired as it goes, so callers can rely on balanced events: void elements such as
`<br>` end at once, an end tag closes everything opened since its start tag, a stray end tag is
ignored, and elements still open at the end of the input are closed.

Errors carry no content: only the kind of problem.
"""

from __future__ import annotations

import codecs
from collections.abc import Iterator
from html.parser import HTMLParser
from typing import BinaryIO

CHUNK = 1 << 16  # decoded characters fed to the parser at a time
MAX_BUFFER = 16 * 1024 * 1024  # what the parser may hold back while a tag or text is unfinished
MAX_DEPTH = 256
MAX_TEXT = 1 << 20  # one text node is cut here (the rest is dropped, not buffered)

VOID = frozenset(
    "area base br col embed hr img input link meta param source track wbr command keygen".split()
)
_SKIPPED = frozenset({"script", "style"})

Event = tuple


class HtmlStreamError(Exception):
    """The input cannot be read as HTML text. The message never contains content."""


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.events: list[Event] = []
        self.stack: list[str] = []
        self._skip = 0
        self.too_deep = False

    # -- tree repair --
    def _open(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in VOID:
            self.events.append(("start", tag, attrs))
            self.events.append(("end", tag))
            return
        if len(self.stack) >= MAX_DEPTH:
            self.too_deep = True
            return
        self.stack.append(tag)
        if tag in _SKIPPED:
            self._skip += 1
        self.events.append(("start", tag, attrs))

    def _close(self, tag: str) -> None:
        if tag in VOID or tag not in self.stack:
            return
        while self.stack:
            top = self.stack.pop()
            if top in _SKIPPED:
                self._skip -= 1
            self.events.append(("end", top))
            if top == tag:
                break

    def close_all(self) -> None:
        while self.stack:
            self._close(self.stack[-1])

    # -- HTMLParser callbacks --
    def handle_starttag(self, tag, attrs):
        self._open(tag, attrs)

    def handle_startendtag(self, tag, attrs):
        self._open(tag, attrs)
        self._close(tag)

    def handle_endtag(self, tag):
        self._close(tag)

    def handle_data(self, data):
        if self._skip == 0 and data:
            self.events.append(("text", data[:MAX_TEXT]))


def _decoder(first: bytes) -> codecs.IncrementalDecoder:
    if first.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return codecs.getincrementaldecoder("utf-16")(errors="strict")
    return codecs.getincrementaldecoder("utf-8-sig")(errors="strict")


def iter_events(
    raw: BinaryIO, *, chunk: int = CHUNK, max_buffer: int = MAX_BUFFER
) -> Iterator[Event]:
    """Events of an HTML document, in order, using memory bounded by `max_buffer`.

    A text that the parser delivered in pieces (a chunk boundary fell inside it) is joined.
    """
    pending: list[str] = []
    size = 0
    for event in _raw_events(raw, chunk, max_buffer):
        if event[0] == "text":
            if size < MAX_TEXT:
                pending.append(event[1])
                size += len(event[1])
            continue
        if pending:
            yield ("text", "".join(pending)[:MAX_TEXT])
            pending, size = [], 0
        yield event
    if pending:
        yield ("text", "".join(pending)[:MAX_TEXT])


def _raw_events(raw: BinaryIO, chunk: int, max_buffer: int) -> Iterator[Event]:
    first = raw.read(chunk)
    decoder = _decoder(first[:2])
    parser = _Collector()
    data = first
    try:
        while True:
            last = not data
            try:
                text = decoder.decode(data, final=last)
            except UnicodeDecodeError:
                raise HtmlStreamError("the file is not valid UTF-8 or UTF-16 text") from None
            parser.feed(text)
            if len(parser.rawdata) > max_buffer:
                raise HtmlStreamError("an unfinished tag or text is larger than the allowed size")
            if parser.too_deep:
                raise HtmlStreamError("elements are nested too deeply")
            yield from parser.events
            parser.events.clear()
            if last:
                break
            data = raw.read(chunk)
        parser.close()
        parser.close_all()
        yield from parser.events
    except (AssertionError, RecursionError):  # html.parser internals on broken input
        raise HtmlStreamError("the file could not be parsed as HTML") from None

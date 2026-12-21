"""Reading a big JSON file one record at a time, with memory bounded by the largest record.

Takeout history files can be gigabytes: one array of small objects, or an object holding such
arrays. `json.load` would need many times the file size in memory. This reader keeps a text
buffer, decodes one element at a time with `JSONDecoder.raw_decode`, and drops what it has
consumed. Standard library only. Errors never contain file content.
"""

from __future__ import annotations

import codecs
import json
from collections.abc import Iterator
from typing import BinaryIO

CHUNK = 1 << 20
LOOKAHEAD = 1 << 16  # a number or literal is only decoded with this much text after it
MAX_RECORD_BYTES = 16 * (1 << 20)

_DECODER = json.JSONDecoder()
_WHITESPACE = " \t\r\n"


class JsonStreamError(Exception):
    """The stream is not JSON of a shape this reader handles, or a record is too large."""


class _Text:
    """A text buffer fed from a binary stream (UTF-8 with or without BOM, or UTF-16)."""

    def __init__(self, raw: BinaryIO, chunk: int, max_record: int) -> None:
        self._raw, self._chunk, self._max = raw, chunk, max_record
        head = raw.read(4)
        encoding = (
            "utf-16" if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"
        )
        self._decoder = codecs.getincrementaldecoder(encoding)("strict")
        self.buf = self._decode(head)
        self.pos = 0
        self.eof = not head

    def _decode(self, data: bytes, final: bool = False) -> str:
        try:
            return self._decoder.decode(data, final)
        except UnicodeDecodeError:
            raise JsonStreamError("not valid UTF-8 or UTF-16 text") from None

    def fill(self) -> bool:
        """Read one more chunk, dropping consumed text. False at the end of the stream."""
        if self.eof:
            return False
        data = self._raw.read(self._chunk)
        if self.pos:
            self.buf = self.buf[self.pos :]
            self.pos = 0
        if not data:
            self.eof = True
            self.buf += self._decode(b"", True)
            return False
        self.buf += self._decode(data)
        return True

    def ensure(self, count: int) -> None:
        while len(self.buf) - self.pos < count and self.fill():
            pass

    def skip_space(self) -> None:
        while True:
            while self.pos < len(self.buf) and self.buf[self.pos] in _WHITESPACE:
                self.pos += 1
            if self.pos < len(self.buf) or not self.fill():
                return

    def peek(self) -> str:
        self.skip_space()
        return self.buf[self.pos] if self.pos < len(self.buf) else ""

    def read_value(self) -> object:
        """Decode the next JSON value, reading more input while it is incomplete."""
        self.skip_space()
        self.ensure(LOOKAHEAD)
        while True:
            try:
                value, end = _DECODER.raw_decode(self.buf, self.pos)
            except (json.JSONDecodeError, RecursionError):
                if len(self.buf) - self.pos > self._max:
                    raise JsonStreamError("a record is larger than the allowed size") from None
                if not self.fill():
                    raise JsonStreamError("not valid JSON") from None
                continue
            self.pos = end
            return value

    def expect(self, char: str) -> None:
        if self.peek() != char:
            raise JsonStreamError("not valid JSON")
        self.pos += 1


def _elements(text: _Text) -> Iterator[object]:
    """The elements of the array whose '[' is next."""
    text.expect("[")
    if text.peek() == "]":
        text.pos += 1
        return
    while True:
        yield text.read_value()
        char = text.peek()
        text.pos += 1
        if char == "]":
            return
        if char != ",":
            raise JsonStreamError("not valid JSON")


def iter_records(
    raw: BinaryIO, *, chunk: int = CHUNK, max_record_bytes: int = MAX_RECORD_BYTES
) -> Iterator[tuple[str | None, object]]:
    """(container key, record) pairs.

    A top-level array gives (None, element) for each element. A top-level object gives, for
    each member that is an array, (key, element) for each element; any other member is
    yielded once as (key, value) when it fits in a record. Raises JsonStreamError.
    """
    text = _Text(raw, chunk, max_record_bytes)
    first = text.peek()
    if first == "[":
        for element in _elements(text):
            yield None, element
    elif first == "{":
        text.pos += 1
        if text.peek() == "}":
            return
        while True:
            key = text.read_value()
            if not isinstance(key, str):
                raise JsonStreamError("not valid JSON")
            text.expect(":")
            if text.peek() == "[":
                for element in _elements(text):
                    yield key, element
            else:
                yield key, text.read_value()
            char = text.peek()
            text.pos += 1
            if char == "}":
                break
            if char != ",":
                raise JsonStreamError("not valid JSON")
    else:
        raise JsonStreamError("not a JSON array or object")

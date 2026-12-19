"""Path syntax for locating fields inside JSON exports.

Used by `ayin inspect` to print where things are, and meant to be pasted into
the per-platform mapping files. Examples::

    Activity."Watch History".Items[].Date    every Date of every element of Items
    Messages.Chats.*[].Created               every value of a map, then its elements
    [].time                                  a top-level array of records

Syntax: `.name` or `."quoted name"` for an object key, `[]` for every element of an
array, `*` for every value of an object whose keys are not named (a "map").
A key literally called * is written quoted ("*"), so it never clashes.
"""

from __future__ import annotations

import re
from typing import Literal, NamedTuple

ELEMENT = "[]"
ANY = "*"

_BARE_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_BARE_PREFIX = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class Step(NamedTuple):
    kind: Literal["key", "element", "any"]
    name: str = ""


class PathError(ValueError):
    """The text is not a valid path (the message never repeats the text)."""


def quote_key(key: str) -> str:
    """The key as it appears in a path: bare when simple, otherwise quoted."""
    if _BARE_KEY.match(key):
        return key
    return '"' + key.replace("\\", "\\\\").replace('"', '\\"') + '"'


def join(parent: str, segment: str) -> str:
    """Append an already formatted key segment (or ANY) to `parent`."""
    return segment if not parent else f"{parent}.{segment}"


def element(parent: str) -> str:
    return parent + ELEMENT


def format_path(steps: list[Step]) -> str:
    out = ""
    for step in steps:
        if step.kind == "element":
            out = element(out)
        elif step.kind == "any":
            out = join(out, ANY)
        else:
            out = join(out, quote_key(step.name))
    return out


def parse(text: str) -> list[Step]:
    """Inverse of format_path."""
    steps: list[Step] = []
    i, n = 0, len(text)
    while i < n:
        if text.startswith(ELEMENT, i):
            steps.append(Step("element"))
            i += len(ELEMENT)
            continue
        if text[i] == ".":
            if not steps:
                raise PathError("path starts with '.'")
            i += 1
        elif steps:
            raise PathError("expected '.' between path segments")
        if i >= n:
            raise PathError("path ends with '.'")
        if text[i] == ANY:
            steps.append(Step("any"))
            i += 1
        elif text[i] == '"':
            key, i = _quoted(text, i + 1)
            steps.append(Step("key", key))
        else:
            match = _BARE_PREFIX.match(text, i)
            if not match:
                raise PathError("invalid key in path")
            steps.append(Step("key", match.group()))
            i = match.end()
    return steps


def _quoted(text: str, i: int) -> tuple[str, int]:
    chars: list[str] = []
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            chars.append(text[i + 1])
            i += 2
        elif ch == '"':
            return "".join(chars), i + 1
        else:
            chars.append(ch)
            i += 1
    raise PathError("unterminated quoted key")

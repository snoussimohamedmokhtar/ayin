"""Finding a stream's list inside an export by its terminal key.

Exports bury the same list under different parent names, some of which are personal, so a
stream is selected by the key the list sits under (`VideoList`) plus optional ancestor
keys it must (`under`) or must not (`not_under`) have. Only dictionaries are walked,
and only their keys are looked at: record lists are never entered, and sections named in
`exclude` are never entered at all.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass

from ayin.jsonfile import n

SHAPES = ("list", "map_of_lists", "map")


class SelectorError(Exception):
    """A stream's selector matched nothing, or ambiguously. Names the stream, never content."""

    def __init__(self, stream: str, message: str) -> None:
        super().__init__(f"stream '{stream}': {message}")
        self.stream = stream


@dataclass(frozen=True)
class Selector:
    key: str
    under: tuple[str, ...] = ()
    not_under: tuple[str, ...] = ()
    shape: str = "list"


@dataclass(frozen=True)
class Selection:
    node: object
    copies: int  # how many identical copies were found (1 if unique)


def _has_shape(node: object, shape: str) -> bool:
    if shape == "list":
        return isinstance(node, list)
    if shape == "map_of_lists":
        return isinstance(node, dict) and all(isinstance(v, list) for v in node.values())
    return isinstance(node, dict)


def _walk(
    node: object, ancestors: tuple[str, ...], exclude: frozenset[str]
) -> Iterator[tuple[str, tuple[str, ...], object]]:
    """(key, ancestor keys, value) for every key of every dictionary reachable from `node`."""
    stack: list[tuple[object, tuple[str, ...]]] = [(node, ancestors)]
    while stack:
        current, path = stack.pop()
        if not isinstance(current, dict):
            continue
        for key, value in current.items():
            if key in exclude:
                continue
            yield key, path, value
            if isinstance(value, dict):
                stack.append((value, (*path, key)))


def _fingerprint(node: object) -> str:
    text = json.dumps(node, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def select(
    root: object, selector: Selector, stream: str, exclude: frozenset[str] = frozenset()
) -> Selection:
    """The one list the selector matches (identical copies count as one)."""
    found: list[object] = []
    for key, ancestors, value in _walk(root, (), exclude):
        if key != selector.key:
            continue
        if not all(name in ancestors for name in selector.under):
            continue
        if any(name in ancestors for name in selector.not_under):
            continue
        if _has_shape(value, selector.shape):
            found.append(value)
    if not found:
        raise SelectorError(stream, "the selector matches no list in the file")
    distinct = {_fingerprint(node) for node in found}
    if len(distinct) > 1:
        raise SelectorError(
            stream,
            f"the selector matches {n(len(distinct))} different lists; "
            "narrow it with under / not_under",
        )
    return Selection(found[0], len(found))


@dataclass(frozen=True)
class ChainResult:
    values: list[object]  # the values of the keys that completed the chain
    reached: int  # how many chain steps were found before the first missing one


def find_chain(
    root: object, chain: tuple[str, ...], skip: frozenset[str] = frozenset()
) -> ChainResult:
    """Values of key `chain[-1]` anywhere whose ancestors include chain[:-1], in that order.

    Only dictionary keys are walked; the one thing read is the value of the final key, so a
    neighbouring field in the same section is never looked at. Sections in `skip` are not
    entered (the first chain element is always allowed: it is the section being asked about).
    """
    values: list[object] = []
    reached = 0
    last = len(chain) - 1
    stack: list[tuple[object, int]] = [(root, 0)]
    while stack:
        current, progress = stack.pop()
        if not isinstance(current, dict):
            continue
        for key, value in current.items():
            if key in skip and key != chain[0]:
                continue
            if progress == last and key == chain[last]:
                values.append(value)
                reached = len(chain)
            step = progress + 1 if progress < last and key == chain[progress] else progress
            reached = max(reached, step)
            if isinstance(value, dict):
                stack.append((value, step))
    return ChainResult(values, reached)

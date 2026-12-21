"""Finding Takeout zip files, grouping their parts, and listing or streaming their members.

Archives are never extracted. Member names are used only to classify (product, extension);
they are not kept in anything that is printed.
"""

from __future__ import annotations

import io
import os
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

_PART = re.compile(r"^(?P<prefix>.+)-(?P<number>\d{3})\.zip\Z", re.IGNORECASE)
EXTENSIONS = ("json", "csv", "html", "mbox")
OTHER_EXTENSION = "other"
SLACK = 1 << 20  # a member may read this much past its declared size, no more


class TakeoutError(Exception):
    """A problem that can be shown. Messages never contain file or folder names."""


@dataclass
class Export:
    """The zip files that belong together: parts -001, -002, ... of one Takeout."""

    parts: dict[int, Path] = field(default_factory=dict)
    folder: bool = False  # an extracted Takeout folder read in place (one "part")

    @property
    def missing(self) -> list[int]:
        """Part numbers below the highest one present that were not given."""
        return [n for n in range(1, max(self.parts, default=0)) if n not in self.parts]


def _is_takeout_name(name: str) -> bool:
    return name.casefold() == "takeout"


def find_folder_exports(root: Path) -> list[Path]:
    """Extracted Takeouts below `root`: folders named Takeout, found without following links.

    If there is none, `root` itself counts when a folder directly inside it is a known product
    (someone extracted a Takeout and kept the folders that were inside it).
    """
    from ayin.takeout import products  # late: products does not need this module

    found: list[Path] = []
    for here, dirs, _files in os.walk(root, followlinks=False):
        dirs.sort()
        keep = []
        for name in dirs:
            child = Path(here, name)
            if child.is_symlink():
                continue
            if _is_takeout_name(name):
                found.append(child)
            else:
                keep.append(name)
        dirs[:] = keep
    if not found and any(
        products.classify_folder(c.name) != products.OTHER
        for c in sorted(root.iterdir())
        if c.is_dir() and not c.is_symlink()
    ):
        found.append(root)
    return found


def collect(paths: list[Path]) -> tuple[list[Export], int]:
    """(exports, number of given files that are not readable zip archives).

    Folders are searched for *.zip files and for extracted Takeout folders. Files named like
    `...-001.zip` are grouped by what precedes the number; any other zip is an export of its
    own, and so is every extracted folder.
    """
    files: list[Path] = []
    folders: list[Path] = []
    for path in paths:
        try:
            if path.is_dir():
                files += sorted(
                    p for p in path.rglob("*") if p.is_file() and p.suffix.lower() == ".zip"
                )
                folders += find_folder_exports(path)
            elif path.is_file():
                files.append(path)
            else:
                raise TakeoutError("an input path does not exist")
        except OSError:
            raise TakeoutError("an input path cannot be read") from None
    groups: dict[str, Export] = {}
    unreadable = 0
    singles = 0
    for file in files:
        if not zipfile.is_zipfile(file):
            unreadable += 1
            continue
        match = _PART.match(file.name)
        if match:
            key = match["prefix"].casefold()
            groups.setdefault(key, Export()).parts[int(match["number"])] = file
        else:
            singles += 1
            groups[f"\0single{singles}"] = Export({1: file})
    exports = [groups[k] for k in sorted(groups)]
    exports += [Export({1: folder}, folder=True) for folder in folders]
    return exports, unreadable


def extension_of(name: str) -> str:
    suffix = name.rsplit(".", 1)[-1].casefold() if "." in name.rsplit("/", 1)[-1] else ""
    return suffix if suffix in EXTENSIONS else OTHER_EXTENSION


@dataclass(frozen=True)
class Member:
    name: str
    size: int  # uncompressed, as declared
    extension: str
    encrypted: bool
    info: zipfile.ZipInfo


class FolderArchive:
    """An extracted Takeout read in place, with the interface of an archive. Never follows
    links: a link inside the folder could lead anywhere on the disk."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def __enter__(self) -> FolderArchive:
        return self

    def __exit__(self, *exc) -> None:
        return None

    def members(self) -> Iterator[Member]:
        for here, dirs, files in os.walk(self.root, followlinks=False):
            dirs.sort()
            dirs[:] = [d for d in dirs if not Path(here, d).is_symlink()]
            for name in sorted(files):
                path = Path(here, name)
                try:
                    if path.is_symlink() or not path.is_file():
                        continue
                    size = path.stat().st_size
                except OSError:
                    continue
                relative = path.relative_to(self.root).as_posix()
                yield Member(relative, size, extension_of(relative), False, path)  # type: ignore[arg-type]


def members(archive: zipfile.ZipFile | FolderArchive) -> Iterator[Member]:
    if isinstance(archive, FolderArchive):
        yield from archive.members()
        return
    for info in archive.infolist():
        if info.is_dir():
            continue
        yield Member(
            info.filename,
            info.file_size,
            extension_of(info.filename),
            bool(info.flag_bits & 0x1),
            info,
        )


class _Limited(io.RawIOBase):
    """A stream that stops, with an error, when it yields more than the member declared."""

    def __init__(self, raw: BinaryIO, limit: int) -> None:
        super().__init__()
        self._raw, self._left = raw, limit

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        data = self._raw.read(len(buffer))
        self._left -= len(data)
        if self._left < 0:
            raise TakeoutError("a member is larger than its declared size")
        buffer[: len(data)] = data
        return len(data)


def open_member(archive: zipfile.ZipFile | FolderArchive, member: Member) -> BinaryIO:
    """The member's bytes as a buffered stream; reading past its declared size is an error."""
    try:
        if isinstance(archive, FolderArchive):
            raw = open(member.info, "rb")  # noqa: SIM115 (closed by the reader that owns it)
        else:
            raw = archive.open(member.info)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError):
        raise TakeoutError("cannot read a member of an archive") from None
    return io.BufferedReader(_Limited(raw, member.size + SLACK))  # type: ignore[return-value]


def open_archive(path: Path) -> zipfile.ZipFile | FolderArchive:
    if path.is_dir():
        return FolderArchive(path)
    try:
        return zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        raise TakeoutError("an archive cannot be read") from None

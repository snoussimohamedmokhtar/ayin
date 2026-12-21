"""Categories of the apps in "Used" records, and which app names may be stored in clear.

The category goes into the database in clear; the app name goes in as a keyed hash unless the
user listed it in google_apps_clear.toml (`apps = ["Name", ...]`).
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from ayin import config
from ayin.merchants.normalize import normalize_text

OTHER = "other"
USER_CATEGORIES_FILE = "google_app_categories.toml"
USER_CLEAR_FILE = "google_apps_clear.toml"


class AppsError(Exception):
    """A categories or clear-names file cannot be used; the message never quotes its content."""


@dataclass(frozen=True)
class Category:
    name: str
    keywords: tuple[str, ...]  # normalised


def load_categories_text(text: str, origin: str) -> list[Category]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise AppsError(f"{origin} is not valid TOML") from None
    entries = data.get("category", [])
    if set(data) - {"category"} or not isinstance(entries, list):
        raise AppsError(f"{origin} must hold [[category]] tables only")
    found = []
    for number, entry in enumerate(entries, 1):
        name = entry.get("name") if isinstance(entry, dict) else None
        keywords = entry.get("keywords") if isinstance(entry, dict) else None
        if (
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(keywords, list)
            or not keywords
            or not all(isinstance(k, str) for k in keywords)
            or set(entry) - {"name", "keywords"}
        ):
            raise AppsError(f"{origin}: category #{number} needs a name and a list of keywords")
        cleaned = tuple(k for k in (normalize_text(k) for k in keywords) if k)
        if not cleaned:
            raise AppsError(f"{origin}: category #{number} has no usable keyword")
        found.append(Category(name.strip(), cleaned))
    return found


class AppRules:
    def __init__(
        self,
        repo: list[Category],
        user: list[Category] | None = None,
        clear: frozenset[str] = frozenset(),
    ) -> None:
        self._levels = [level for level in (user or [], repo) if level]
        self._clear = clear

    @classmethod
    def from_config(cls) -> AppRules:
        text = (
            resources.files("ayin.google")
            .joinpath("app_categories.toml")
            .read_text(encoding="utf-8")
        )
        repo = load_categories_text(text, "app_categories.toml")
        base = config.data_dir()
        user: list[Category] = []
        clear: frozenset[str] = frozenset()
        if base is not None:
            path = base / USER_CATEGORIES_FILE
            if path.is_file():
                user = load_categories_text(_read(path), USER_CATEGORIES_FILE)
            clear = load_clear(base / USER_CLEAR_FILE)
        return cls(repo, user, clear)

    def category(self, app_name: str) -> str:
        """User categories beat the repo's; the longest keyword wins; none: "other"."""
        padded = f" {normalize_text(app_name)} "
        for level in self._levels:
            best: tuple[int, str] | None = None
            for category in level:
                for keyword in category.keywords:
                    if f" {keyword} " in padded and (best is None or len(keyword) > best[0]):
                        best = (len(keyword), category.name)
            if best is not None:
                return best[1]
        return OTHER

    def is_clear(self, app_name: str) -> bool:
        return normalize_text(app_name) in self._clear


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise AppsError(f"{path.name} cannot be read") from None


def load_clear(path: Path) -> frozenset[str]:
    if not path.is_file():
        return frozenset()
    try:
        data = tomllib.loads(_read(path))
    except tomllib.TOMLDecodeError:
        raise AppsError(f"{path.name} is not valid TOML") from None
    apps = data.get("apps", [])
    if not isinstance(apps, list) or not all(isinstance(a, str) for a in apps):
        raise AppsError(f'{path.name} must hold: apps = ["Name", ...]')
    return frozenset(n for n in (normalize_text(a) for a in apps) if n)

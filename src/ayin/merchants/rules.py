"""Entity rules (merchants, counterparties): loading, validation, matching."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Protocol

from ayin import config
from ayin.merchants.normalize import normalize_text

KINDS = ("merchant", "counterparty")
_RULE_KEYS = {"name", "category", "kind", "keywords", "regex"}


class RulesError(ValueError):
    pass


@dataclass(frozen=True)
class EntityMatch:
    kind: str
    name: str
    category: str | None
    method: str
    detail: str


class Matcher(Protocol):
    """Extension point (e.g. a later LLM fallback), tried in order by the linker.

    `candidates` returns the best-ranked matches for a normalized text: empty
    means "no opinion, try the next matcher"; several distinct entities mean a
    conflict. Links are stored with `method`, and links carrying a method
    owned by the matchers in a run are recomputed by that run.
    """

    method: str

    def candidates(self, normalized_text: str) -> list[EntityMatch]: ...


@dataclass(frozen=True)
class Rule:
    name: str
    category: str
    kind: str
    keywords: tuple[str, ...]
    patterns: tuple[re.Pattern[str], ...]

    def best_match(self, normalized_text: str) -> tuple[int, str] | None:
        """Longest match as (length, detail); equal lengths keep file order."""
        best: tuple[int, str] | None = None
        padded = f" {normalized_text} "
        for keyword in self.keywords:
            if f" {keyword} " in padded and (best is None or len(keyword) > best[0]):
                best = (len(keyword), f"keyword:{keyword}")
        for pattern in self.patterns:
            found = pattern.search(normalized_text)
            if found and found.group(0) and (best is None or len(found.group(0)) > best[0]):
                best = (len(found.group(0)), f"regex:{pattern.pattern}")
        return best


class RuleMatcher:
    method = "rule"

    def __init__(self, user_rules: list[Rule], repo_rules: list[Rule]) -> None:
        overridden = {rule.name for rule in user_rules}
        self._levels = (
            user_rules,
            [rule for rule in repo_rules if rule.name not in overridden],
        )

    @classmethod
    def from_config(cls) -> RuleMatcher:
        repo_text = (
            resources.files("ayin.merchants")
            .joinpath("default_rules.toml")
            .read_text(encoding="utf-8")
        )
        repo_rules = load_rules_text(repo_text, origin="default_rules.toml")
        user_path = config.user_merchant_rules_path()
        user_rules = load_rules_file(user_path) if user_path else []
        return cls(user_rules, repo_rules)

    def candidates(self, normalized_text: str) -> list[EntityMatch]:
        # User rules beat repo rules outright; within a level the longest
        # match wins and ties are all returned (in file order) so the linker
        # can tell a same-merchant tie from a real conflict.
        for level in self._levels:
            hits = [(found, rule) for rule in level if (found := rule.best_match(normalized_text))]
            if hits:
                top = max(length for (length, _), _ in hits)
                return [
                    EntityMatch(rule.kind, rule.name, rule.category, self.method, detail)
                    for (length, detail), rule in hits
                    if length == top
                ]
        return []


def load_rules_file(path: Path) -> list[Rule]:
    return load_rules_text(path.read_text(encoding="utf-8"), origin=str(path))


def load_rules_text(text: str, origin: str) -> list[Rule]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise RulesError(f"{origin}: invalid TOML: {exc}") from exc

    unknown = set(data) - {"rule"}
    if unknown:
        raise RulesError(f"{origin}: unknown top-level key(s) {sorted(unknown)}")
    entries = data.get("rule", [])
    if not isinstance(entries, list):
        raise RulesError(f"{origin}: 'rule' must be an array of tables ([[rule]])")

    rules = [_parse_rule(entry, f"{origin}: rule #{i}") for i, entry in enumerate(entries, 1)]
    _check_same_name_consistency(rules, origin)
    return rules


def _parse_rule(entry: object, where: str) -> Rule:
    if not isinstance(entry, dict):
        raise RulesError(f"{where}: expected a table")

    name = entry.get("name")
    if not isinstance(name, str) or not name.strip():
        raise RulesError(f"{where}: 'name' must be a non-empty string")
    where = f"{where} ({name.strip()!r})"

    unknown = set(entry) - _RULE_KEYS
    if unknown:
        raise RulesError(f"{where}: unknown key(s) {sorted(unknown)}")

    category = entry.get("category")
    if not isinstance(category, str) or not category.strip():
        raise RulesError(f"{where}: 'category' must be a non-empty string")

    kind = entry.get("kind", "merchant")
    if kind not in KINDS:
        raise RulesError(f"{where}: 'kind' must be one of {list(KINDS)}, got {kind!r}")

    raw_keywords = _string_list(entry, "keywords", where)
    raw_regexes = _string_list(entry, "regex", where)
    if not raw_keywords and not raw_regexes:
        raise RulesError(f"{where}: needs at least one keyword or regex")

    keywords = []
    for keyword in raw_keywords:
        normalized = normalize_text(keyword)
        if not normalized:
            raise RulesError(f"{where}: keyword {keyword!r} is empty after normalization")
        keywords.append(normalized)

    patterns = []
    for regex in raw_regexes:
        try:
            patterns.append(re.compile(regex))
        except re.error as exc:
            raise RulesError(f"{where}: invalid regex {regex!r}: {exc}") from exc

    return Rule(
        name=name.strip(),
        category=category.strip(),
        kind=kind,
        keywords=tuple(keywords),
        patterns=tuple(patterns),
    )


def _string_list(entry: dict, key: str, where: str) -> list[str]:
    value = entry.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise RulesError(f"{where}: {key!r} must be a list of strings")
    return value


def _check_same_name_consistency(rules: list[Rule], origin: str) -> None:
    first_seen: dict[str, Rule] = {}
    for rule in rules:
        first = first_seen.setdefault(rule.name, rule)
        if (first.kind, first.category) != (rule.kind, rule.category):
            raise RulesError(
                f"{origin}: rules named {rule.name!r} disagree on kind or category"
            )

"""Windows event-id mapping: (log, provider, event id) -> Ayin event type.

The mapping is data (TOML), not code: the repo ships winlog_events.toml, and a
user file in AYIN_DATA_DIR is read first. Unmapped events keep type 'other'.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from ayin import config

LOGS = ("System", "Application")
OTHER = "other"
KNOWN_TYPES = (
    "boot",
    "shutdown",
    "unexpected_shutdown",
    "sleep",
    "wake",
    "app_crash",
    "app_hang",
    "update_installed",
    "update_failed",
)
SESSION_STARTS = ("boot", "wake")
SESSION_ENDS = ("shutdown", "sleep")
CRASH_TYPES = ("app_crash", "app_hang")
_KEYS = {"type", "log", "provider", "ids", "app"}
MAX_EVENT_ID = 65535


class MappingError(ValueError):
    """A bad mapping file. The message names the file and the entry."""


@dataclass(frozen=True)
class EventRule:
    type: str
    log: str
    provider: str
    ids: tuple[int, ...]
    app: bool = False


def _key(log: str, provider: str, event_id: int) -> tuple[str, str, int]:
    # Provider names are case-insensitive on Windows.
    return log, provider.casefold(), event_id


class WinlogMapping:
    def __init__(self, user_rules: list[EventRule], repo_rules: list[EventRule]) -> None:
        self._table: dict[tuple[str, str, int], EventRule] = {}
        for rules in (repo_rules, user_rules):  # user entries overwrite repo ones
            for rule in rules:
                for event_id in rule.ids:
                    self._table[_key(rule.log, rule.provider, event_id)] = rule

    @classmethod
    def from_config(cls) -> WinlogMapping:
        repo_text = (
            resources.files("ayin.connectors")
            .joinpath("winlog_events.toml")
            .read_text(encoding="utf-8")
        )
        repo_rules = load_mapping_text(repo_text, origin="winlog_events.toml")
        user_path = config.user_winlog_mapping_path()
        user_rules = load_mapping_file(user_path) if user_path else []
        return cls(user_rules, repo_rules)

    def rule_for(self, log: str, provider: str, event_id: int) -> EventRule | None:
        return self._table.get(_key(log, provider, event_id))

    def type_for(self, log: str, provider: str, event_id: int) -> str:
        rule = self.rule_for(log, provider, event_id)
        return rule.type if rule else OTHER


def load_mapping_file(path: Path) -> list[EventRule]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise MappingError(f"{path.name}: cannot read file: {type(exc).__name__}") from None
    return load_mapping_text(text, origin=path.name)


def load_mapping_text(text: str, origin: str) -> list[EventRule]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise MappingError(f"{origin}: invalid TOML: {exc}") from None
    unknown = sorted(set(data) - {"event"})
    if unknown:
        raise MappingError(f"{origin}: unknown top-level key(s) {unknown}; expected [[event]]")
    entries = data.get("event", [])
    if not isinstance(entries, list):
        raise MappingError(f"{origin}: 'event' must be an array of tables ([[event]])")

    rules = [_parse_entry(entry, f"{origin}: event #{n}") for n, entry in enumerate(entries, 1)]
    seen: dict[tuple[str, str, int], int] = {}
    for n, rule in enumerate(rules, 1):
        for event_id in rule.ids:
            key = _key(rule.log, rule.provider, event_id)
            if key in seen:
                raise MappingError(
                    f"{origin}: event #{n}: id {event_id} of {rule.provider!r} is already "
                    f"mapped by event #{seen[key]}"
                )
            seen[key] = n
    return rules


def _parse_entry(entry: object, where: str) -> EventRule:
    if not isinstance(entry, dict):
        raise MappingError(f"{where}: expected a table")
    for key in sorted(entry):
        if key not in _KEYS:
            raise MappingError(f"{where}: field {key!r}: unknown field")
    for key in ("type", "log", "provider", "ids"):
        if key not in entry:
            raise MappingError(f"{where}: field {key!r}: missing")
    for key in ("type", "log", "provider"):
        if not isinstance(entry[key], str) or not entry[key].strip():
            raise MappingError(f"{where}: field {key!r}: must be a non-empty string")
    if entry["type"] not in KNOWN_TYPES:
        raise MappingError(
            f"{where}: field 'type': must be one of {', '.join(KNOWN_TYPES)} "
            f"(unmapped events are '{OTHER}' automatically)"
        )
    if entry["log"] not in LOGS:
        raise MappingError(f"{where}: field 'log': must be one of {', '.join(LOGS)}")
    ids = entry["ids"]
    if (
        not isinstance(ids, list)
        or not ids
        or not all(
            isinstance(i, int) and not isinstance(i, bool) and 0 <= i <= MAX_EVENT_ID
            for i in ids
        )
    ):
        raise MappingError(
            f"{where}: field 'ids': must be a non-empty list of whole numbers 0-{MAX_EVENT_ID}"
        )
    if len(set(ids)) != len(ids):
        raise MappingError(f"{where}: field 'ids': lists the same id twice")
    app = entry.get("app", False)
    if not isinstance(app, bool):
        raise MappingError(f"{where}: field 'app': must be true or false")
    return EventRule(
        type=entry["type"],
        log=entry["log"],
        provider=entry["provider"].strip(),
        ids=tuple(ids),
        app=app,
    )

"""Per-platform mapping files: which list, which fields, how to read them.

A mapping is data (TOML). The repo ships `mappings/<platform>.toml` (field names only);
`AYIN_DATA_DIR/social/<platform>.toml`, if present, replaces it completely. Only fields named
in a mapping are ever read from a record.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import UTC, timedelta, timezone
from importlib import resources

from ayin import config
from ayin.social.select import SHAPES, Selector

HASH_KINDS = ("content", "user", "source")
GROUP_HASHES = ("conversation", "live")
MAX_ENUM_LIMIT = 100

_TOP_KEYS = {"platform", "assume_zone", "exclude", "profile", "stream"}
_STREAM_KEYS = {
    "name",
    "select",
    "each",
    "type",
    "time",
    "hash",
    "value",
    "enum",
    "direction",
    "group_hash",
    "calibrate",
}
_SELECT_KEYS = {"key", "under", "not_under", "shape"}


class SocialMappingError(ValueError):
    """A bad mapping or settings file. The message names the file and the entry."""


@dataclass(frozen=True)
class Stream:
    name: str
    select: Selector
    type: str | None  # fixed type, or None when `sent`/`received` are used
    type_sent: str | None
    type_received: str | None
    type_unknown: str | None
    time_field: str
    each: str | None = None
    hashes: tuple[tuple[str, str], ...] = ()  # (kind, field)
    value_field: str | None = None
    value_unit: str | None = None
    enums: tuple[tuple[str, int], ...] = ()  # (field, max distinct values)
    direction_field: str | None = None
    group_hash: str | None = None
    calibrate_field: str | None = None

    @property
    def fields(self) -> tuple[str, ...]:
        """Every record field this stream may read (the allow-list)."""
        names = [self.time_field]
        names += [field for _, field in self.hashes]
        names += [field for field, _ in self.enums]
        for extra in (self.value_field, self.direction_field, self.calibrate_field):
            if extra:
                names.append(extra)
        return tuple(dict.fromkeys(names))


@dataclass(frozen=True)
class SocialMapping:
    platform: str
    assume_zone: str
    exclude: frozenset[str]
    username_path: tuple[str, ...]
    streams: tuple[Stream, ...]

    @property
    def assume_tz(self) -> timezone:
        return parse_offset(self.assume_zone)


def parse_offset(text: str) -> timezone:
    """'UTC' or '+HH:MM' / '-HH:MM' as a fixed-offset timezone."""
    if text.upper() == "UTC":
        return UTC
    if len(text) == 6 and text[0] in "+-" and text[3] == ":" and (text[1:3] + text[4:]).isdigit():
        hours, minutes = int(text[1:3]), int(text[4:])
        if hours <= 14 and minutes < 60:
            delta = timedelta(hours=hours, minutes=minutes)
            return timezone(-delta if text[0] == "-" else delta)
    raise ValueError(text)


def _fail(origin: str, where: str, message: str) -> SocialMappingError:
    return SocialMappingError(f"{origin}: {where}: {message}")


def _string(origin: str, where: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _fail(origin, where, "must be a non-empty string")
    return value


def _strings(origin: str, where: str, value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise _fail(origin, where, "must be a list of strings")
    return tuple(value)


def _table(origin: str, where: str, value: object, allowed: set[str]) -> dict:
    if not isinstance(value, dict):
        raise _fail(origin, where, "must be a table")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise _fail(origin, where, f"unknown key '{unknown[0]}'")
    return value


def _parse_stream(origin: str, number: int, raw: object) -> Stream:
    where = f"stream #{number}"
    raw = _table(origin, where, raw, _STREAM_KEYS)
    name = _string(origin, where, raw.get("name"))
    where = f"stream '{name}'"
    select_raw = _table(origin, f"{where}: select", raw.get("select"), _SELECT_KEYS)
    shape = select_raw.get("shape", "list")
    if shape not in SHAPES:
        raise _fail(origin, where, f"select.shape must be one of {', '.join(SHAPES)}")
    selector = Selector(
        key=_string(origin, f"{where}: select.key", select_raw.get("key")),
        under=_strings(origin, f"{where}: select.under", select_raw.get("under", [])),
        not_under=_strings(origin, f"{where}: select.not_under", select_raw.get("not_under", [])),
        shape=shape,
    )
    each = raw.get("each")
    if each is not None:
        _string(origin, f"{where}: each", each)
        if shape != "map":
            raise _fail(origin, where, "each needs select.shape = 'map'")
    type_sent = type_received = type_unknown = fixed = None
    type_raw = raw.get("type")
    if isinstance(type_raw, dict):
        type_raw = _table(origin, f"{where}: type", type_raw, {"sent", "received", "unknown"})
        type_sent = _string(origin, f"{where}: type.sent", type_raw.get("sent"))
        type_received = _string(origin, f"{where}: type.received", type_raw.get("received"))
        type_unknown = type_raw.get("unknown")
        if type_unknown is not None:
            _string(origin, f"{where}: type.unknown", type_unknown)
    else:
        fixed = _string(origin, f"{where}: type", type_raw)
    direction = raw.get("direction")
    if direction is not None:
        _string(origin, f"{where}: direction", direction)
    if (direction is None) != (type_sent is None):
        raise _fail(origin, where, "direction and type.sent/received go together")
    group = raw.get("group_hash")
    if group is not None and group not in GROUP_HASHES:
        raise _fail(origin, where, f"group_hash must be one of {', '.join(GROUP_HASHES)}")
    if group is not None and shape == "list":
        raise _fail(origin, where, "group_hash needs a map shape (the key is what is hashed)")
    hashes: list[tuple[str, str]] = []
    for kind, field in _table(
        origin, f"{where}: hash", raw.get("hash", {}), set(HASH_KINDS)
    ).items():
        hashes.append((kind, _string(origin, f"{where}: hash.{kind}", field)))
    value_field = value_unit = None
    if "value" in raw:
        table = _table(origin, f"{where}: value", raw["value"], {"field", "unit"})
        value_field = _string(origin, f"{where}: value.field", table.get("field"))
        value_unit = _string(origin, f"{where}: value.unit", table.get("unit"))
    enums: list[tuple[str, int]] = []
    enum_raw = raw.get("enum", {})
    if not isinstance(enum_raw, dict):
        raise _fail(origin, where, "enum must be a table of field = limit")
    for field, limit in enum_raw.items():
        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or not 1 <= limit <= MAX_ENUM_LIMIT
        ):
            raise _fail(origin, where, f"enum.{field} needs a limit from 1 to {MAX_ENUM_LIMIT}")
        enums.append((field, limit))
    calibrate = None
    if "calibrate" in raw:
        table = _table(origin, f"{where}: calibrate", raw["calibrate"], {"epoch"})
        calibrate = _string(origin, f"{where}: calibrate.epoch", table.get("epoch"))
    return Stream(
        name=name,
        select=selector,
        type=fixed,
        type_sent=type_sent,
        type_received=type_received,
        type_unknown=type_unknown,
        time_field=_string(origin, f"{where}: time", raw.get("time")),
        each=each,
        hashes=tuple(hashes),
        value_field=value_field,
        value_unit=value_unit,
        enums=tuple(enums),
        direction_field=direction,
        group_hash=group,
        calibrate_field=calibrate,
    )


def load_mapping_text(text: str, origin: str) -> SocialMapping:
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise SocialMappingError(f"{origin}: not valid TOML ({exc})") from None
    raw = _table(origin, "file", raw, _TOP_KEYS)
    platform = _string(origin, "platform", raw.get("platform"))
    zone = raw.get("assume_zone", "UTC")
    try:
        parse_offset(_string(origin, "assume_zone", zone))
    except ValueError:
        raise _fail(origin, "assume_zone", "must be 'UTC' or an offset like +01:00") from None
    profile = _table(origin, "profile", raw.get("profile", {}), {"username_path"})
    username_path = _strings(origin, "profile.username_path", profile.get("username_path", []))
    streams = [_parse_stream(origin, i, s) for i, s in enumerate(raw.get("stream", []), start=1)]
    if not streams:
        raise _fail(origin, "file", "no [[stream]] entries")
    names = [s.name for s in streams]
    for name in names:
        if names.count(name) > 1:
            raise _fail(origin, "file", f"stream name '{name}' is used twice")
    if any(s.direction_field for s in streams) and not username_path:
        raise _fail(origin, "profile", "username_path is needed for streams with a direction")
    return SocialMapping(
        platform=platform,
        assume_zone=zone,
        exclude=frozenset(_strings(origin, "exclude", raw.get("exclude", []))),
        username_path=username_path,
        streams=tuple(streams),
    )


def load_mapping(platform: str) -> SocialMapping:
    """The user's mapping for `platform` if there is one, else the one shipped in the repo."""
    user_path = config.user_social_mapping_path(platform)
    if user_path:
        try:
            text = user_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise SocialMappingError(
                f"{user_path.name}: cannot read file: {type(exc).__name__}"
            ) from None
        return load_mapping_text(text, origin=user_path.name)
    resource = resources.files("ayin.social").joinpath("mappings", f"{platform}.toml")
    if not resource.is_file():
        raise SocialMappingError(f"no mapping for platform '{platform}'")
    return load_mapping_text(resource.read_text(encoding="utf-8"), origin=f"{platform}.toml")


def settings_username() -> str | None:
    """The optional `username` from settings.toml: a fallback for exports without a profile name.

    Used in memory only, to tell sent from received messages. It is never printed or stored.
    """
    path = config.user_settings_path()
    if path is None:
        return None
    try:
        value = tomllib.loads(path.read_text(encoding="utf-8")).get("username")
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    return value if isinstance(value, str) and value.strip() else None


def local_offset_text() -> str:
    """The local UTC offset from AYIN_DATA_DIR/settings.toml, e.g. '+01:00'.

    Refuses (with instructions) when it isn't set: guessing a zone would silently shift
    every time-of-day in later analyses.
    """
    path = config.user_settings_path()
    how = (
        f"Create {config.USER_SETTINGS_FILE} in your data folder ({config.DATA_DIR_ENV}) "
        'containing: local_offset = "+01:00" (your own offset from UTC, no daylight saving).'
    )
    if path is None:
        raise SocialMappingError(f"local_offset is not set. {how}")
    try:
        settings = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise SocialMappingError(f"{path.name} cannot be read as TOML. {how}") from None
    value = settings.get("local_offset")
    if not isinstance(value, str):
        raise SocialMappingError(f"local_offset is missing from {path.name}. {how}")
    try:
        parse_offset(value)
    except ValueError:
        raise SocialMappingError(
            f"local_offset in {path.name} is not valid: use a form like +01:00"
        ) from None
    return "+00:00" if value.upper() == "UTC" else value

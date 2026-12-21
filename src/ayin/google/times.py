"""Times of Google activity: JSON is exact UTC; HTML is read by the zone policy.

The policy: an explicit offset or an unambiguous abbreviation is exact; an ambiguous
abbreviation (IST, CST, BST, AST) is skipped unless settings.toml says what it means
(`[takeout.zones]  IST = "+05:30"`); a date with no zone is read in the local offset, which is a
guess and is counted; a numeric date whose day/month order is unknown is skipped.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from ayin import config
from ayin.takeout.activity import parse_offset
from ayin.takeout.dateshape import ZONES, DateShape

EXACT = "exact"
GUESSED = "guessed"  # no zone in the text: read in the local offset
NO_TIME = "no time"
AMBIGUOUS_ZONE = "ambiguous zone"
UNKNOWN_ORDER = "unknown day-month order"


class ZoneSettingsError(Exception):
    """settings.toml has a bad [takeout.zones] table; the message never quotes it."""


@dataclass(frozen=True)
class ZonePolicy:
    local_minutes: int  # minutes east of UTC, for dates with no zone
    overrides: dict[str, int] = field(default_factory=dict)  # ambiguous abbreviation -> minutes


def load_overrides() -> dict[str, int]:
    """The `[takeout.zones]` table of settings.toml, as {abbreviation: minutes east}."""
    path = config.user_settings_path()
    if path is None:
        return {}
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8")).get("takeout", {}).get("zones", {})
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, AttributeError):
        raise ZoneSettingsError("settings.toml cannot be read") from None
    if not isinstance(table, dict):
        raise ZoneSettingsError("[takeout.zones] in settings.toml must be a table")
    found: dict[str, int] = {}
    for name, value in table.items():
        try:
            if not isinstance(value, str):
                raise ValueError(value)
            found[name.upper()] = parse_offset(value)
        except ValueError:
            raise ZoneSettingsError(
                '[takeout.zones] in settings.toml: each zone is written like IST = "+05:30"'
            ) from None
    return found


def html_time(shape: DateShape, policy: ZonePolicy) -> tuple[datetime | None, str]:
    """(UTC time to the second, how it was obtained) or (None, the reason it cannot be)."""
    if shape.minute is None:
        return None, NO_TIME
    if shape.day is None:
        return None, UNKNOWN_ORDER
    if shape.zone == "none":
        offset, how = policy.local_minutes, GUESSED
    elif shape.offset is not None:
        offset, how = shape.offset, EXACT
    elif shape.zone in policy.overrides:
        offset, how = policy.overrides[shape.zone], EXACT
    elif shape.zone in ZONES or shape.zone == "unknown":
        return None, AMBIGUOUS_ZONE
    else:
        return None, NO_TIME
    day = datetime.fromordinal(shape.day)
    local = day + timedelta(minutes=shape.minute, seconds=shape.second or 0)
    return (local - timedelta(minutes=offset)).replace(tzinfo=UTC), how


def json_time(text: object) -> datetime | None:
    """An ISO time with a zone (usually Z) as UTC to the second; None if it is not one."""
    if not isinstance(text, str) or len(text) < 19 or len(text) > 40:
        return None
    try:
        moment = datetime.fromisoformat(text.strip())
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone(UTC).replace(microsecond=0)


def epoch_micro_time(value: object) -> datetime | None:
    """Chrome's `time_usec` (microseconds since 1970) as UTC to the second."""
    if isinstance(value, str) and value.isdigit():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not 10**14 <= value < 4 * 10**15:
        return None
    return datetime.fromtimestamp(value // 1_000_000, UTC)

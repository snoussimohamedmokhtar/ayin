"""Bank profiles: the repo registry plus user profiles from AYIN_DATA_DIR/profiles/*.toml."""

from __future__ import annotations

import codecs
import re
import tomllib
from dataclasses import fields
from datetime import datetime
from pathlib import Path

from ayin.config import user_profiles_dir
from ayin.connectors.profiles.base import BankProfile
from ayin.connectors.profiles.fake_bank_tn import PROFILE as FAKE_BANK_TN

# Repo profiles. Only fake banks live in the repo; real ones are user profiles.
PROFILES: dict[str, BankProfile] = {FAKE_BANK_TN.name: FAKE_BANK_TN}

_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
_OFFSET = re.compile(r"^[+-]\d{2}:\d{2}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_STRING_FIELDS = {
    "name",
    "delimiter",
    "date_format",
    "decimal_separator",
    "encoding",
    "currency",
    "tz_offset",
    "date_column",
    "description_column",
    "reference_column",
    "amount_column",
    "debit_column",
    "credit_column",
}
_REQUIRED = (
    "delimiter",
    "date_format",
    "decimal_separator",
    "encoding",
    "currency",
    "decimal_places",
    "tz_offset",
    "date_column",
    "description_column",
)
_ALL_FIELDS = {f.name for f in fields(BankProfile)}


class ProfileError(ValueError):
    """A bad user profile. The message names the file and the field."""


def load_profile_file(path: Path) -> BankProfile:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ProfileError(f"{path.name}: invalid TOML: {exc}") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileError(f"{path.name}: cannot read file: {type(exc).__name__}") from None
    return _build_profile(path.name, path.stem, data)


def _build_profile(file: str, default_name: str, data: dict) -> BankProfile:
    def fail(field: str, problem: str) -> ProfileError:
        return ProfileError(f"{file}: field {field!r}: {problem}")

    for key in sorted(data):
        if key not in _ALL_FIELDS:
            raise fail(key, "unknown field")
    data = {"name": default_name, **data}
    for key in _REQUIRED:
        if key not in data:
            raise fail(key, "missing")
    for key, value in data.items():
        if key in _STRING_FIELDS:
            if not isinstance(value, str) or not value:
                raise fail(key, "must be a non-empty string")
        elif key == "decimal_places" and (
            not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 6
        ):
            raise fail(key, "must be a whole number from 0 to 6")

    if not _NAME.match(data["name"]):
        raise fail("name", "use only letters, digits, '_', '-' and '.'")
    for key in ("delimiter", "decimal_separator"):
        if len(data[key]) != 1:
            raise fail(key, "must be exactly one character")
    if data["delimiter"] == data["decimal_separator"]:
        raise fail("decimal_separator", "must differ from delimiter")
    try:
        codecs.lookup(data["encoding"])
    except LookupError:
        raise fail("encoding", "unknown encoding") from None
    if not _CURRENCY.match(data["currency"]):
        raise fail("currency", "must be a 3-letter uppercase code such as TND")
    if not _OFFSET.match(data["tz_offset"]):
        raise fail("tz_offset", "must look like +01:00")
    try:
        sample = datetime(2026, 1, 2)
        if datetime.strptime(sample.strftime(data["date_format"]), data["date_format"]) != sample:
            raise ValueError
    except ValueError:
        raise fail("date_format", "not a usable strptime format (day, month, year)") from None
    has_amount = "amount_column" in data
    debit_credit = [key for key in ("debit_column", "credit_column") if key in data]
    if has_amount == bool(debit_credit) or len(debit_credit) == 1:
        raise fail(
            "amount_column",
            "set either amount_column, or both debit_column and credit_column (not both forms)",
        )
    return BankProfile(**data)


def load_user_profiles(directory: Path | None) -> dict[str, BankProfile]:
    """All *.toml profiles in `directory`, in file-name order; errors name the file."""
    if directory is None or not directory.is_dir():
        return {}
    profiles: dict[str, BankProfile] = {}
    owners: dict[str, str] = {}
    for path in sorted(directory.glob("*.toml")):
        profile = load_profile_file(path)
        if profile.name in profiles:
            raise ProfileError(
                f"{path.name}: field 'name': {profile.name!r} is already defined in "
                f"{owners[profile.name]}"
            )
        profiles[profile.name] = profile
        owners[profile.name] = path.name
    return profiles


def available_profiles() -> dict[str, BankProfile]:
    """Repo profiles, then user profiles; a user profile replaces a repo one of the same name."""
    return {**PROFILES, **load_user_profiles(user_profiles_dir())}

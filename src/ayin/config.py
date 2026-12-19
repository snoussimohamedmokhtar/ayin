"""The single place that reads AYIN_DATA_DIR (real user data, outside the repo)."""

from __future__ import annotations

import os
from pathlib import Path

DATA_DIR_ENV = "AYIN_DATA_DIR"
USER_MERCHANT_RULES_FILE = "merchant_rules.toml"
USER_PROFILES_DIR = "profiles"
USER_WINLOG_MAPPING_FILE = "winlog_events.toml"
USER_SETTINGS_FILE = "settings.toml"
USER_SOCIAL_DIR = "social"
SOCIAL_SECRET_FILE = "social_secret.key"
DATABASE_FILE = "ayin.db"


def data_dir() -> Path | None:
    value = os.environ.get(DATA_DIR_ENV)
    return Path(value) if value else None


def user_merchant_rules_path() -> Path | None:
    """Path to the user's merchant rules file, or None if it doesn't exist."""
    base = data_dir()
    if base is None:
        return None
    path = base / USER_MERCHANT_RULES_FILE
    return path if path.is_file() else None


def user_winlog_mapping_path() -> Path | None:
    """The user's Windows event-id mapping file, or None if it doesn't exist."""
    base = data_dir()
    if base is None:
        return None
    path = base / USER_WINLOG_MAPPING_FILE
    return path if path.is_file() else None


def user_profiles_dir() -> Path | None:
    """AYIN_DATA_DIR/profiles, or None if there is no data dir or no such folder."""
    base = data_dir()
    if base is None:
        return None
    path = base / USER_PROFILES_DIR
    return path if path.is_dir() else None


def user_settings_path() -> Path | None:
    """AYIN_DATA_DIR/settings.toml, or None if it doesn't exist."""
    base = data_dir()
    if base is None:
        return None
    path = base / USER_SETTINGS_FILE
    return path if path.is_file() else None


def user_social_mapping_path(platform: str) -> Path | None:
    """AYIN_DATA_DIR/social/<platform>.toml, or None. Replaces the repo mapping entirely."""
    base = data_dir()
    if base is None:
        return None
    path = base / USER_SOCIAL_DIR / f"{platform}.toml"
    return path if path.is_file() else None


def social_secret_path() -> Path | None:
    """Where the keyed-hash secret lives: AYIN_DATA_DIR/social_secret.key."""
    base = data_dir()
    return None if base is None else base / SOCIAL_SECRET_FILE


def database_path() -> Path | None:
    """The database file: AYIN_DATA_DIR/ayin.db. None if AYIN_DATA_DIR is unset."""
    base = data_dir()
    return None if base is None else base / DATABASE_FILE


class ConfigError(RuntimeError):
    """The environment is not set up safely (e.g. data dir missing or inside the repo)."""


def repo_root() -> Path | None:
    """The source checkout this package runs from (nearest ancestor with .git), if any."""
    for parent in Path(__file__).resolve().parents:
        if (parent / ".git").exists():
            return parent.resolve()
    return None


def _same_or_inside(path: Path, root: Path) -> bool:
    # normcase: Windows paths are case-insensitive.
    candidate = Path(os.path.normcase(str(path)))
    return candidate == Path(os.path.normcase(str(root))) or Path(
        os.path.normcase(str(root))
    ) in candidate.parents


def checked_data_dir() -> Path:
    """AYIN_DATA_DIR as a resolved path that exists and is outside the repo.

    Resolves symlinks and '..' before comparing, so a link or a relative path
    can't smuggle real data into the checkout.
    """
    base = data_dir()
    if base is None:
        raise ConfigError(
            f"{DATA_DIR_ENV} is not set. Point it at a folder outside the repo "
            "that holds your real data and the Ayin database."
        )
    resolved = base.resolve()
    if not resolved.is_dir():
        raise ConfigError(f"{DATA_DIR_ENV} is not an existing folder: {resolved}")
    if is_inside_repo(resolved):
        raise ConfigError(
            f"{DATA_DIR_ENV} ({resolved}) is inside the source repo ({repo_root()}). "
            "Real data must live outside the repo."
        )
    return resolved


def is_inside_repo(path: Path) -> bool:
    """True if `path` (symlinks and '..' resolved; it need not exist) is in the checkout."""
    root = repo_root()
    return root is not None and _same_or_inside(path.resolve(), root.resolve())

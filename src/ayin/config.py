"""The single place that reads AYIN_DATA_DIR (real user data, outside the repo)."""

from __future__ import annotations

import os
from pathlib import Path

DATA_DIR_ENV = "AYIN_DATA_DIR"
USER_MERCHANT_RULES_FILE = "merchant_rules.toml"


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

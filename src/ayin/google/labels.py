"""The user's own action wording: `google_labels.toml` in the data folder.

```toml
[labels]
"phrase as it begins a title or label" = "searched"   # or used, visited, watched, viewed,
                                                       # prompted, ignore
```

A phrase matches the start of a title (JSON) or of a label (HTML), accents and case ignored.
The user's phrases count before the built-in table; the longest phrase wins. `ignore` means the
records are recognised and left out. Error messages never quote the file.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from ayin import config
from ayin.takeout import activity

FILE = "google_labels.toml"


class LabelsError(Exception):
    """The labels file cannot be used; the message never quotes its content."""


def load_text(text: str, origin: str = FILE) -> dict[str, str]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise LabelsError(f"{origin} is not valid TOML") from None
    table = data.get("labels", {})
    if set(data) - {"labels"} or not isinstance(table, dict):
        raise LabelsError(f"{origin} must hold a [labels] table only")
    found: dict[str, str] = {}
    for number, (phrase, word) in enumerate(table.items(), 1):
        if not isinstance(word, str) or word.strip().casefold() not in activity.EXTRA_VERBS:
            raise LabelsError(
                f"{origin}: entry #{number} must map to one of: "
                + ", ".join(activity.EXTRA_VERBS)
            )
        if not phrase.strip():
            raise LabelsError(f"{origin}: entry #{number} has an empty phrase")
        found[phrase] = word.strip().casefold()
    return found


def load() -> dict[str, str]:
    """The mapping from AYIN_DATA_DIR/google_labels.toml; empty when there is no file."""
    base = config.data_dir()
    if base is None:
        return {}
    path: Path = base / FILE
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise LabelsError(f"{FILE} cannot be read") from None
    return load_text(text)

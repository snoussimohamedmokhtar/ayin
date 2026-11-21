"""Text normalization used for merchant matching and unmatched grouping."""

from __future__ import annotations

import re
import unicodedata

# Anything that isn't a letter (any script, so Arabic survives): digits,
# punctuation, symbols, underscores. Removing digits also drops store numbers.
_NON_LETTERS = re.compile(r"[\W\d_]+")


def normalize_text(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    without_marks = "".join(c for c in decomposed if not unicodedata.combining(c))
    letters_only = _NON_LETTERS.sub(" ", without_marks.upper())
    return " ".join(letters_only.split())

"""Recognising dates in Takeout HTML by their SHAPE, without ever keeping what they said.

`date_shape(text)` returns what kind of date the text is: a pattern made only of this module's
own tokens (`MON D, YYYY, H:MM:SS AMPM ZONE`), the language of the month name, which zone form
was written, whether the clock has 12 or 24 hours, and the calendar day as an ordinal (so a
caller can count days spanned). It returns None when the text is not wholly a date.

Nothing here guesses silently: a numeric date such as 03/04/2026 has an unknown order unless a
number above 12 settles it, and an abbreviation that stands for several zones (IST, CST, BST,
AST) is flagged ambiguous. Month names, weekday names and zone abbreviations come from fixed
tables for English, French and Arabic; a word in none of them makes the text "not a date".
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date

ENGLISH, FRENCH, ARABIC = "English", "French", "Arabic"
LANGUAGES = (ENGLISH, FRENCH, ARABIC)
MAX_LENGTH = 80

# --- tables ---------------------------------------------------------------------------------

_MONTHS: dict[str, dict[int, tuple[str, ...]]] = {
    ENGLISH: {
        1: ("january", "jan"),
        2: ("february", "feb"),
        3: ("march", "mar"),
        4: ("april", "apr"),
        5: ("may",),
        6: ("june", "jun"),
        7: ("july", "jul"),
        8: ("august", "aug"),
        9: ("september", "sept", "sep"),
        10: ("october", "oct"),
        11: ("november", "nov"),
        12: ("december", "dec"),
    },
    FRENCH: {
        1: ("janvier", "janv"),
        2: ("février", "févr", "fév"),
        3: ("mars",),
        4: ("avril", "avr"),
        5: ("mai",),
        6: ("juin",),
        7: ("juillet", "juil"),
        8: ("août",),
        9: ("septembre", "sept"),
        10: ("octobre", "oct"),
        11: ("novembre", "nov"),
        12: ("décembre", "déc"),
    },
    ARABIC: {
        1: ("يناير", "كانون الثاني", "جانفي"),
        2: ("فبراير", "شباط", "فيفري"),
        3: ("مارس", "آذار"),
        4: ("أبريل", "نيسان", "أفريل"),
        5: ("مايو", "أيار", "ماي"),
        6: ("يونيو", "حزيران", "جوان"),
        7: ("يوليو", "تموز", "جويلية"),
        8: ("أغسطس", "آب", "أوت"),
        9: ("سبتمبر", "أيلول"),
        10: ("أكتوبر", "تشرين الأول"),
        11: ("نوفمبر", "تشرين الثاني"),
        12: ("ديسمبر", "كانون الأول"),
    },
}
_WEEKDAYS = (
    "monday tuesday wednesday thursday friday saturday sunday mon tue tues wed thu thur thurs"
    " fri sat sun lundi mardi mercredi jeudi vendredi samedi dimanche lun mer jeu ven sam dim"
    " الاثنين الثلاثاء الأربعاء الخميس الجمعة السبت الأحد"
).split()
_CONNECTORS = ("at", "à", "في")
_AM = ("am", "a.m", "ص")
_PM = ("pm", "p.m", "م")

# abbreviation -> (minutes east of UTC, ambiguous?). A connector may use only the unambiguous
# ones, and an ambiguous one only when the user has said what it means.
ZONES: dict[str, tuple[int | None, bool]] = {
    "UTC": (0, False),
    "GMT": (0, False),
    "WET": (0, False),
    "WEST": (60, False),
    "CET": (60, False),
    "CEST": (120, False),
    "EET": (120, False),
    "EEST": (180, False),
    "MSK": (180, False),
    "EST": (-300, False),
    "EDT": (-240, False),
    "MST": (-420, False),
    "MDT": (-360, False),
    "PST": (-480, False),
    "PDT": (-420, False),
    "IST": (None, True),
    "CST": (None, True),
    "BST": (None, True),
    "AST": (None, True),
}


def fold(text: str) -> str:
    """The text without accents, hamza signs or other combining marks (case is kept)."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def strip_marks(text: str) -> str:
    """Lower-case letters without accents, hamza signs or other combining marks."""
    return fold(text.casefold())


_DIGITS = {ord(c): str(i) for i, c in enumerate("٠١٢٣٤٥٦٧٨٩")}
_DIGITS.update({ord(c): str(i) for i, c in enumerate("۰۱۲۳۴۵۶۷۸۹")})
_DROPPED = dict.fromkeys(
    [0x200E, 0x200F, 0x061C, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069]
)
_SPACES = dict.fromkeys([0xA0, 0x202F, 0x2009, 0x2007, 0x200A, 0x2002, 0x2003], " ")
_TRANSLATION = {**_DROPPED, **_SPACES, **_DIGITS}


def _clean(text: str) -> str:
    text = text.translate(_TRANSLATION)
    text = text.replace("،", ",").replace("\u2212", "-").replace("\u2013", "-")
    return " ".join(text.split())


def _month_lookup() -> tuple[dict[str, tuple[int, frozenset[str]]], re.Pattern]:
    found: dict[str, tuple[int, set[str]]] = {}
    for language, months in _MONTHS.items():
        for number, names in months.items():
            for name in names:
                key = strip_marks(name)
                if key in found:
                    found[key][1].add(language)
                else:
                    found[key] = (number, {language})
    names = sorted(found, key=len, reverse=True)
    pattern = re.compile(
        r"(?<![^\W\d_])(" + "|".join(re.escape(n) for n in names) + r")\.?(?![^\W\d_])",
        re.IGNORECASE,
    )
    return {k: (v[0], frozenset(v[1])) for k, v in found.items()}, pattern


_MONTH_BY_NAME, _MONTH_RE = _month_lookup()
_WEEKDAY_SET = frozenset(strip_marks(w) for w in _WEEKDAYS)
_CONNECTOR_SET = frozenset(strip_marks(w) for w in _CONNECTORS)
_AM_SET = frozenset(strip_marks(w) for w in _AM)
_PM_SET = frozenset(strip_marks(w) for w in _PM)

_TOKEN = re.compile(
    r"""
    (?P<iso>(?<!\d)(?:19|20)\d{2}([-/.])\d{1,2}\2\d{1,2}(?!\d))
  | (?P<time>(?<!\d)\d{1,2}:\d{2}(?::\d{2})?(?!\d))
  | (?P<offset>(?:UTC|GMT|غرينتش)\s?[+-]\s?\d{1,2}(?::?\d{2})?)
  | (?P<year>(?<!\d)(?:19|20)\d{2}(?!\d))
  | (?P<num>(?<!\d)\d{1,2}(?!\d))
  | (?P<word>[^\W\d_]+(?:\.[^\W\d_]+)*\.?)
  | (?P<sep>[,/.\-:])
  | (?P<space>\s+)
    """,
    re.VERBOSE | re.IGNORECASE,
)


@dataclass(frozen=True)
class DateShape:
    pattern: str  # made of tokens: MON D N YYYY H:MM[:SS] AMPM ZONE and punctuation
    language: str | None  # of the month name: English, French, Arabic, "English or French"
    zone: str  # "none", "offset", "unknown", or an abbreviation from ZONES
    clock: str  # "12-hour", "24-hour" or "none"
    order: str | None  # numeric dates only: "day first", "month first", "unknown"
    day: int | None  # calendar day as an ordinal, when it can be known
    minute: int | None = None  # minute of the day as written (24-hour), when there is a time
    offset: int | None = None  # minutes east of UTC when the zone is explicit and unambiguous
    second: int | None = None  # second of the minute, when the time has seconds


def _language_name(languages: frozenset[str]) -> str:
    return " or ".join(sorted(languages, key=LANGUAGES.index))


def date_shape(text: str) -> DateShape | None:
    """The shape of `text` if the whole text is a date (with time and zone, if written)."""
    if len(text) > MAX_LENGTH * 2:
        return None
    cleaned = _clean(text)
    if not cleaned or len(cleaned) > MAX_LENGTH or not any(c.isdigit() for c in cleaned):
        return None
    tokens = _scan(fold(cleaned))
    return None if tokens is None else _interpret(tokens)


def _scan(text: str) -> list[tuple[str, str]] | None:
    """(kind, text) tokens covering the whole text, month names found first; else None."""
    out: list[tuple[str, str]] = []
    position = 0
    while position < len(text):
        month = _MONTH_RE.match(text, position)
        if month:
            out.append(("month", month.group(1)))
            position = month.end()
            continue
        found = _TOKEN.match(text, position)
        if not found:
            return None
        kind = "iso" if found.group("iso") else found.lastgroup
        if kind != "space":
            out.append((kind, found.group(0)))
        position = found.end()
    return out


def _looks_like_zone(text: str) -> bool:
    word = text.rstrip(".")
    return word.isascii() and word.isalpha() and word.isupper() and 2 <= len(word) <= 5


def _interpret(tokens: list[tuple[str, str]]) -> DateShape | None:
    kinds = [k for k, _ in tokens]
    months = [t for k, t in tokens if k == "month"]
    nums = [t for k, t in tokens if k == "num"]
    times = kinds.count("time")
    if times > 1 or kinds.count("year") + kinds.count("iso") != 1 or len(months) > 1:
        return None
    pattern: list[str] = []
    marker = None
    zone = "none"
    language = None
    for kind, text in tokens:
        if kind == "iso":
            pattern.append(f"YYYY{text[4]}N{text[4]}N")
        elif kind == "time":
            pattern.append("H:MM:SS" if text.count(":") == 2 else "H:MM")
        elif kind == "year":
            pattern.append("YYYY")
        elif kind == "num":
            pattern.append("D" if months else "N")
        elif kind == "month":
            pattern.append("MON")
            language = _language_name(_MONTH_BY_NAME[strip_marks(text).rstrip(".")][1])
        elif kind == "offset":
            if zone != "none":
                return None
            zone = "offset"
            pattern.append("ZONE")
        elif kind == "sep":
            pattern.append(text)
        else:  # a word
            word = strip_marks(text).rstrip(".")
            if word in _AM_SET or word in _PM_SET:
                if marker is not None:
                    return None
                marker = word
                pattern.append("AMPM")
            elif word in _WEEKDAY_SET or word in _CONNECTOR_SET:
                continue
            elif word.upper() in ZONES or word == "غرينتش" or _looks_like_zone(text):
                if zone != "none":
                    return None
                zone = (
                    "GMT"
                    if word == "غرينتش"
                    else word.upper()
                    if word.upper() in ZONES
                    else "unknown"
                )
                pattern.append("ZONE")
            else:
                return None
    if marker is not None and times == 0:
        return None
    clock = "none" if times == 0 else "12-hour" if marker is not None else "24-hour"
    day, order = _calendar_day(tokens, months, nums)
    if day is False:
        return None
    minute = _minute_of_day(tokens, marker)
    offset = _zone_offset(tokens, zone)
    second = _second(tokens) if minute is not None else None
    return DateShape(
        _tidy(" ".join(pattern)), language, zone, clock, order, day, minute, offset, second
    )


def _minute_of_day(tokens, marker: str | None) -> int | None:
    found = next((t for k, t in tokens if k == "time"), None)
    if found is None:
        return None
    parts = found.split(":")
    hour, minute = int(parts[0]), int(parts[1])
    if marker is not None:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if marker in _PM_SET else 0)
    if hour > 23 or minute > 59:
        return None
    return hour * 60 + minute


def _second(tokens) -> int | None:
    found = next((t for k, t in tokens if k == "time"), None)
    parts = found.split(":") if found else []
    return int(parts[2]) if len(parts) > 2 and int(parts[2]) < 60 else None


def _zone_offset(tokens, zone: str) -> int | None:
    if zone == "offset":
        text = next(t for k, t in tokens if k == "offset")
        found = re.search(r"([+-])\s?(\d{1,2}):?(\d{2})?$", text)
        if found is None:
            return None
        minutes = int(found.group(2)) * 60 + int(found.group(3) or 0)
        return -minutes if found.group(1) == "-" else minutes
    return ZONES[zone][0] if zone in ZONES else None


def _tidy(shape: str) -> str:
    shape = re.sub(r"\s+([,.:])", r"\1", shape)
    shape = re.sub(r"\s*([/-])\s*", r"\1", shape)
    return shape.strip(" ,.-")


def _calendar_day(tokens, months, nums) -> tuple[int | None | bool, str | None]:
    """(ordinal day; None if unknown; False if impossible, and the order of numeric dates)."""
    iso = next((t for k, t in tokens if k == "iso"), None)
    year = next((int(t) for k, t in tokens if k == "year"), None)
    try:
        if iso:
            y, m, d = (int(p) for p in re.split(r"[-/.]", iso))
            return date(y, m, d).toordinal(), None
        if months:
            if len(nums) != 1:
                return False, None
            month = _MONTH_BY_NAME[strip_marks(months[0]).rstrip(".")][0]
            return date(year, month, int(nums[0])).toordinal(), None
        if len(nums) != 2:
            return False, None
        first, second = int(nums[0]), int(nums[1])
        if first > 12 >= second:
            return date(year, second, first).toordinal(), "day first"
        if second > 12 >= first:
            return date(year, first, second).toordinal(), "month first"
        if first > 12 and second > 12:
            return False, None
        return None, "unknown"
    except ValueError:
        return False, None

"""The fixed vocabulary of Takeout products, and how folder names are matched to it.

A report may print a product name only if it is one of the canonical English names below.
Takeout folder names change with the account language, so each product also has a few known
translations; a folder that matches nothing is counted as "other" and its name is never shown.
"""

from __future__ import annotations

import unicodedata

OTHER = "other"
MY_ACTIVITY = "My Activity"
YOUTUBE = "YouTube"
CHROME = "Chrome"
FIT = "Fit"

# canonical name -> folder names (normalised: lower case, no accents) that mean it
PRODUCT_ALIASES: dict[str, tuple[str, ...]] = {
    YOUTUBE: ("youtube", "youtube and youtube music", "youtube et youtube music", "يوتيوب"),
    CHROME: ("chrome", "google chrome"),
    MY_ACTIVITY: ("my activity", "mon activite", "نشاطي"),
    FIT: ("fit", "google fit"),
    "Maps": ("maps", "google maps", "maps your places", "cartes", "خرائط"),
    "Location": (
        "location history",
        "location history timeline",
        "historique des positions",
        "chronologie",
        "timeline",
    ),
    "Photos": ("google photos", "photos", "صور google"),
    "Gmail": ("mail", "gmail", "messagerie"),
    "Drive": ("drive", "google drive"),
    "Calendar": ("calendar", "google calendar", "agenda"),
    "Contacts": ("contacts", "contacts google"),
    "Keep": ("keep", "google keep"),
    "Tasks": ("tasks", "google tasks", "taches"),
    "Pay": ("google pay", "pay"),
    "Play Store": ("google play store", "play store"),
    "Assistant": ("assistant", "google assistant"),
    "Search": ("search", "recherche"),
    "Android": ("android", "android device configuration service"),
    "Saved": ("saved", "enregistre"),
    "Profile": ("profile", "profil"),
    "Account": ("google account", "compte google", "access log activity"),
}
# product folders that may also appear below My Activity, with the same translations
SUB_PRODUCTS = (
    YOUTUBE,
    CHROME,
    "Search",
    "Maps",
    "Assistant",
    "Play Store",
    "Photos",
    "Gmail",
    "Android",
)

# Only these products have their JSON and CSV members opened to describe their structure.
# Profile and Account are read only for their field names and types, to learn where Takeout
# holds the account identity.
IDENTITY = ("Profile", "Account")
INSPECTED = (YOUTUBE, CHROME, MY_ACTIVITY, FIT, *IDENTITY)

# Words that mark a folder as holding history inside a product (translations included).
HISTORY_ALIASES = ("history", "historique", "التاريخ", "سجل")

HISTORY = "history"
ITEM_OTHER = "other files"

_LOOKUP = {}


def normalise(name: str) -> str:
    """Lower case, accents removed, punctuation turned into single spaces."""
    text = unicodedata.normalize("NFKD", name.casefold())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join("".join(ch if ch.isalnum() else " " for ch in text).split())


def _build() -> None:
    for canonical, aliases in PRODUCT_ALIASES.items():
        for alias in aliases:
            _LOOKUP[normalise(alias)] = canonical


_build()


def classify_folder(name: str) -> str:
    """The canonical product for a folder name, or OTHER. Exact match after normalising."""
    return _LOOKUP.get(normalise(name), OTHER)


def classify_sub_product(name: str) -> str:
    found = classify_folder(name)
    return found if found in SUB_PRODUCTS else OTHER


def is_history_folder(name: str) -> bool:
    return normalise(name) in {normalise(a) for a in HISTORY_ALIASES}


def item_of(parts: list[str]) -> tuple[str, str]:
    """(product, item) for the folder parts of a member, with the top "Takeout" folder removed.

    The item says which part of a product a file belongs to, so that a product with HTML
    history next to CSV subscriptions is judged per item: My Activity by sub-product, YouTube
    and Chrome by "history" against everything else.
    """
    if not parts:
        return OTHER, ""
    product = classify_folder(parts[0])
    below = parts[1:]
    if product == MY_ACTIVITY:
        return product, classify_sub_product(below[0]) if below else OTHER
    if product in (YOUTUBE, CHROME):
        return product, HISTORY if any(is_history_folder(p) for p in below) else ITEM_OTHER
    return product, ""


def vocabulary_words() -> str:
    """Every product name that a report may print, as text for the output guard."""
    names = {OTHER, *PRODUCT_ALIASES, HISTORY, ITEM_OTHER}
    return " ".join(sorted(names))


def top_level_parts(member_name: str) -> list[str]:
    """Folder parts of a zip member path, without the file name and the "Takeout" folder."""
    parts = [p for p in member_name.replace("\\", "/").split("/") if p]
    parts = parts[:-1]
    if parts and normalise(parts[0]) == "takeout":
        parts = parts[1:]
    return parts

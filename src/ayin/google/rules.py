"""Which Google activity becomes which event type, and what is left out.

The decision uses only two fixed vocabularies: the product (from the caption cell or the
`header`/`products` fields) and the action verb (from the per-language label table), both
reduced to their English names by `ayin.takeout.activity`. Nothing is guessed: an unknown verb
or product is counted as "other" and skipped.
"""

from __future__ import annotations

from dataclasses import dataclass

SEARCH = "search"
VISIT = "visit"
APP_USE = "app_use"
YOUTUBE_WATCH = "youtube_watch"
YOUTUBE_SEARCH = "youtube_search"
AI_PROMPT = "ai_prompt"
CHROME_VISIT = "chrome_visit"
EVENT_TYPES = (SEARCH, VISIT, APP_USE, YOUTUBE_WATCH, YOUTUBE_SEARCH, AI_PROMPT, CHROME_VISIT)

# Products that are left out for privacy: the location rule, mail, photos, files, audio.
EXCLUDED_PRODUCTS = frozenset({"Ads", "Maps", "Gmail", "Photos", "Drive", "Google Assistant"})
# The folders below My Activity that are not even opened.
EXCLUDED_ITEMS = frozenset({"Maps", "Gmail", "Photos", "Assistant"})

RULES: dict[tuple[str, str], str] = {
    ("Search", "Searched for"): SEARCH,
    ("Image Search", "Searched for"): SEARCH,
    ("Video Search", "Searched for"): SEARCH,
    ("Search", "Visited"): VISIT,
    ("YouTube", "Watched"): YOUTUBE_WATCH,
    ("YouTube", "Searched for"): YOUTUBE_SEARCH,
    ("Google Play Store", "Used"): APP_USE,
    ("Android", "Used"): APP_USE,
}
GEMINI = "Gemini Apps"
GEMINI_VERBS = frozenset({"Prompted", "Asked", "Used", "Said", "Sent"})

# The stream of apps that Google logs in batches: only the day is trusted.
DAY_ONLY = frozenset({APP_USE})

# Reasons something is not stored (fixed words, so they can be printed).
EXCLUDED = "excluded product"
ADS = "ads"
NOT_USED = "product not used"
UNKNOWN_PRODUCT = "unknown product"
OTHER_VERB = "other verb"
NO_TIME = "no usable time"
EXCLUDED_DOMAIN = "excluded domain"
NO_TARGET = "no usable link or name"
REASONS = (
    EXCLUDED,
    ADS,
    NOT_USED,
    UNKNOWN_PRODUCT,
    OTHER_VERB,
    NO_TIME,
    EXCLUDED_DOMAIN,
    NO_TARGET,
)


@dataclass(frozen=True)
class Decision:
    event_type: str | None
    reason: str | None = None  # why not, when event_type is None
    product: str | None = None  # the English product name, None when unknown


def classify(product: str | None, verb: str | None, from_ads: bool = False) -> Decision:
    """`product` and `verb` are canonical English names (None: not in the tables)."""
    if product is None:
        return Decision(None, UNKNOWN_PRODUCT)
    if product in EXCLUDED_PRODUCTS:
        return Decision(None, EXCLUDED, product)
    if from_ads:
        return Decision(None, ADS, product)
    if product == GEMINI:
        if verb in GEMINI_VERBS:
            return Decision(AI_PROMPT, None, product)
        return Decision(None, OTHER_VERB, product)
    known_product = any(p == product for p, _ in RULES)
    if not known_product:
        return Decision(None, NOT_USED, product)
    found = RULES.get((product, verb or ""))
    if found is None:
        return Decision(None, OTHER_VERB, product)
    return Decision(found, None, product)

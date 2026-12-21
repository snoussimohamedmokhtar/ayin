"""What a My Activity page says, counted: action labels, products and hours of the day.

Everything printed comes from a fixed table (an action verb or a product name, in English,
French or Arabic, printed in English) or is a number. Anything not in the tables prints as
`<label N>` or `<product N>`, N being its rank, never its text. Dates are used only for the
hour of the day, the active days and the first and last day.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

from ayin.takeout.dateshape import ZONES, DateShape, strip_marks

TOP = 30
MAX_DISTINCT = 500  # distinct unknown labels or products remembered; the rest share one bucket

# canonical (printed) name -> spellings in English, French and Arabic
LABELS: dict[str, tuple[str, ...]] = {
    "Used": ("Used", "A utilisé", "Utilisé", "استخدمت", "تم استخدام"),
    "Visited": ("Visited", "A consulté", "Consulté", "A visité", "Visité", "زرت", "تمت زيارة"),
    "Searched for": (
        "Searched for",
        "Searched",
        "A recherché",
        "Recherché",
        "Recherche",
        "بحثت عن",
        "بحث عن",
    ),
    "Watched": ("Watched", "A regardé", "Regardé", "شاهدت", "تمت مشاهدة"),
    "Viewed": ("Viewed", "A vu", "Vu", "A affiché", "عرضت", "تم عرض"),
    "Installed": ("Installed", "A installé", "Installé", "ثبّتّ", "ثبتّ", "تم تثبيت"),
    "Uninstalled": ("Uninstalled", "A désinstallé", "Désinstallé", "ألغيت تثبيت"),
    "Updated": ("Updated", "A mis à jour", "Mis à jour", "حدّثت", "تم تحديث"),
    "Opened": ("Opened", "A ouvert", "Ouvert", "فتحت", "تم فتح"),
    "Subscribed to": (
        "Subscribed to",
        "Abonné à",
        "Vous êtes abonné à",
        "S'est abonné à",
        "اشتركت في",
    ),
    "Liked": ("Liked", "A aimé", "Aimé", "أعجبت بـ", "أعجبت"),
    "Disliked": ("Disliked", "N'a pas aimé", "Je n'aime pas", "لم يعجبني"),
    "Shared": ("Shared", "A partagé", "Partagé", "شاركت"),
    "Played": ("Played", "A lu la vidéo", "A joué", "Joué", "شغّلت", "شغلت"),
    "Listened to": ("Listened to", "A écouté", "Écouté", "استمعت إلى"),
    "Saved": ("Saved", "A enregistré", "Enregistré", "حفظت"),
    "Deleted": ("Deleted", "A supprimé", "Supprimé", "حذفت"),
    "Downloaded": ("Downloaded", "A téléchargé", "Téléchargé", "نزّلت", "نزلت"),
    "Followed": ("Followed", "A suivi", "Suivi", "تابعت"),
    "Clicked": ("Clicked", "A cliqué sur", "Cliqué sur", "نقرت على"),
    "Dismissed": ("Dismissed", "A fermé", "Fermé", "تجاهلت"),
    "Said": ("Said", "A dit", "Dit", "قلت"),
    "Asked": ("Asked", "A demandé", "Demandé", "سألت"),
    "Reviewed": ("Reviewed", "A évalué", "Évalué", "قيّمت", "قيمت"),
    "Rated": ("Rated", "A noté", "Noté"),
    "Commented on": ("Commented on", "A commenté", "Commenté", "علّقت على", "علقت على"),
    "Bought": ("Bought", "A acheté", "Acheté", "اشتريت"),
    "Added": ("Added", "A ajouté", "Ajouté", "أضفت"),
    "Removed": ("Removed", "A retiré", "Retiré", "أزلت"),
    "Sent": ("Sent", "A envoyé", "Envoyé", "أرسلت"),
    "Read": ("Read", "A lu", "Lu", "قرأت"),
    "Called": ("Called", "A appelé", "Appelé", "اتصلت بـ"),
    "Started": ("Started", "A démarré", "Démarré", "بدأت"),
    "Prompted": (
        "Prompted", "A envoyé le prompt", "A envoyé la requête", "Requête envoyée", "أرسلت طلبا",
    ),
    "Skipped": ("Skipped", "A passé", "Passé", "تخطيت"),
}

PRODUCTS: dict[str, tuple[str, ...]] = {
    "Search": ("Search", "Google Search", "Recherche", "Recherche Google", "البحث", "بحث Google"),
    "YouTube": ("YouTube",),
    "YouTube Music": ("YouTube Music",),
    "Google Play Store": (
        "Google Play Store",
        "Play Store",
        "Google Play",
        "متجر Google Play",
        "متجر Play",
    ),
    "Android": ("Android",),
    "Maps": ("Maps", "Google Maps", "Cartes", "Google Maps", "خرائط Google", "الخرائط"),
    "Gmail": ("Gmail",),
    "Discover": ("Discover", "Google Discover", "Découvrir", "اكتشاف"),
    "Gemini Apps": ("Gemini Apps", "Applications Gemini", "تطبيقات Gemini", "Gemini"),
    "Google Assistant": ("Google Assistant", "Assistant", "Assistant Google", "مساعد Google"),
    "Image Search": (
        "Image Search",
        "Google Images",
        "Recherche d'images",
        "Recherche d'images Google",
        "بحث الصور",
        "بحث الصور في Google",
    ),
    "Video Search": (
        "Video Search",
        "Recherche de vidéos",
        "Recherche de vidéos Google",
        "بحث الفيديو",
        "بحث الفيديوهات",
    ),
    "Images": ("Images", "Google Images Activity", "Images Google", "الصور"),
    "AI Mode": ("AI Mode", "Mode IA", "Mode IA Google", "وضع الذكاء الاصطناعي"),
    "Help": ("Help", "Google Help", "Aide", "Aide Google", "المساعدة"),
    "Google Analytics": ("Google Analytics", "Analytics", "Google Analytique", "تحليلات Google"),
    "Lens": ("Lens", "Google Lens", "Objectif Google"),
    "Ads": ("Ads", "Google Ads", "Annonces", "Annonces Google", "الإعلانات", "إعلانات Google"),
    "Chrome": ("Chrome", "Google Chrome"),
    "Shopping": ("Shopping", "Google Shopping", "Achats", "Google Achats", "التسوق"),
    "News": ("News", "Google News", "Actualités", "Google Actualités", "الأخبار"),
    "Books": ("Books", "Google Books", "Livres", "Google Livres", "Play Livres", "كتب Google"),
    "Drive": ("Drive", "Google Drive"),
    "Photos": ("Photos", "Google Photos", "صور Google"),
    "Translate": ("Translate", "Google Translate", "Traduction", "Google Traduction", "الترجمة"),
    "Calendar": ("Calendar", "Google Calendar", "Agenda", "Google Agenda", "التقويم"),
    "Fit": ("Fit", "Google Fit"),
    "Pay": ("Pay", "Google Pay"),
    "Hotels": ("Hotels", "Google Hotels", "Hôtels"),
    "Flights": ("Flights", "Google Flights", "Vols"),
}


def _lookup(table: dict[str, tuple[str, ...]]) -> list[tuple[str, str]]:
    pairs = {(strip_marks(v).rstrip(" :.").strip(), name) for name, vs in table.items() for v in vs}
    return sorted(pairs, key=lambda p: (-len(p[0]), p[0]))


_LABEL_PAIRS = _lookup(LABELS)
_PRODUCT_MAP = dict(_lookup(PRODUCTS))

VOCABULARY_TEXT = " ".join(
    [
        *LABELS,
        *PRODUCTS,
        "label labels product products COUNT PERCENT LABEL PRODUCT more not shown N",
        "DATE SELECTION records with exactly one several no date shaped text in the first content",
        "cell RULE record timestamp is only the last and a time caption dates are ignored",
        "records without a skipped HOURS HOUR ACTIVE DAYS FIRST LAST local offset as written",
        "converted zone ambiguous or unknown order of day month all items item other",
        "ACTIVITY CONTENT CELL LABELS PRODUCTS TIMESTAMPS SCOPE",
        "by action each chosen index counted named",
        "CLUSTERS DISTINCT MINUTES PER MINUTE SHARING A MINUTE WITH 5 OR MORE OTHERS LARGEST",
        "UNKNOWN PRODUCT NAMES not for pasting DUPLICATES and equal on time to the second",
        "action label link match unique without",
        " ".join(ZONES),
    ]
)


def match_label(text: str) -> str | None:
    """The canonical verb that `text` starts with, or None."""
    key = strip_marks(text).strip(" :.")
    for variant, name in _LABEL_PAIRS:
        if key == variant or key.startswith(variant + " ") or key.startswith(variant + ":"):
            return name
    return None


def split_label(text: str) -> tuple[str | None, str]:
    """(canonical verb, the rest of the text) for a title such as "Searched for something".

    The longest verb at the start wins; the rest keeps its own spelling. (None, text) when the
    text starts with no known verb.
    """
    words = text.split()
    folded = [strip_marks(w).strip(":.") for w in words]
    for variant, name in _LABEL_PAIRS:
        parts = variant.split()
        if len(parts) <= len(words) and folded[: len(parts)] == parts:
            return name, " ".join(words[len(parts) :])
    return None, text


def match_product(text: str) -> str | None:
    key = strip_marks(text).strip(" :.")
    for candidate in (key, re.sub(r"^google\s+", "", key)):
        if candidate in _PRODUCT_MAP:
            return _PRODUCT_MAP[candidate]
    return None


def parse_offset(text: str) -> int:
    """'+01:00' as minutes east of UTC. Raises ValueError."""
    found = re.fullmatch(r"([+-])(\d{2}):(\d{2})", text.strip())
    if found is None or int(found.group(2)) > 14 or int(found.group(3)) > 59:
        raise ValueError(text)
    minutes = int(found.group(2)) * 60 + int(found.group(3))
    return -minutes if found.group(1) == "-" else minutes


CLUSTER_MIN = 6  # a record shares its minute with 5 or more others when its minute has 6


@dataclass
class Bucket:
    hours: list[int] = field(default_factory=lambda: [0] * 24)
    days: set = field(default_factory=set)
    minutes: Counter = field(default_factory=Counter)  # local minute (day * 1440 + minute) -> n

    def add(self, day: int, minute: int) -> None:
        self.hours[minute // 60] += 1
        self.days.add(day)
        self.minutes[day * 1440 + minute] += 1


@dataclass
class ActivityStats:
    local_offset: int | None = None  # minutes east of UTC; None: hours as written
    show_products: bool = False  # print unknown product names (for the user's terminal only)
    track_keys: bool = False  # keep (time, label, link) keys, to compare two items
    keys: Counter = field(default_factory=Counter)
    no_key: int = 0
    records: int = 0
    no_cell: int = 0
    no_label: int = 0
    labels: Counter = field(default_factory=Counter)  # canonical name or ("?", raw text)
    products: Counter = field(default_factory=Counter)
    no_product: int = 0
    dates: Counter = field(default_factory=Counter)  # "one", "several", "none"
    converted: int = 0
    as_written: int = 0
    skipped_zone: int = 0
    skipped_order: int = 0
    total: Bucket = field(default_factory=Bucket)
    by_product: dict = field(default_factory=dict)

    def _count(self, counter: Counter, key) -> object:
        if isinstance(key, tuple) and key not in counter and len(counter) >= MAX_DISTINCT:
            key = ("?", "")  # the shared bucket for everything past the cap
        counter[key] += 1
        return key

    def add_record(
        self,
        *,
        label: str | None,
        product: str | None,
        dates: list[DateShape],
        has_cell: bool,
        link: str | None = None,
    ) -> None:
        self.records += 1
        if not has_cell:
            self.no_cell += 1
        known_label = None
        if label is None:
            self.no_label += 1
        else:
            known_label = match_label(label)
            self._count(self.labels, known_label if known_label else ("?", label[:200]))
        if product is None:
            self.no_product += 1
            product_key = None
        else:
            known = match_product(product)
            product_key = self._count(self.products, known if known else ("?", product[:200]))
        self.dates["one" if len(dates) == 1 else "several" if dates else "none"] += 1
        if not dates:
            return
        if self.track_keys:
            self._key(dates[-1], known_label or label or "", link or "")
        moment = self._local(dates[-1])
        if moment is None:
            return
        self.total.add(*moment)
        if product_key is not None:
            bucket = self.by_product.get(product_key)
            if bucket is None and len(self.by_product) < MAX_DISTINCT:
                bucket = self.by_product[product_key] = Bucket()
            if bucket is not None:
                bucket.add(*moment)

    def _key(self, shape: DateShape, label: str, link: str) -> None:
        """Time to the second (UTC when the zone is explicit), action label and hashed link."""
        if shape.minute is None or shape.day is None or shape.second is None:
            self.no_key += 1
            return
        seconds = shape.day * 86400 + shape.minute * 60 + shape.second
        seconds -= (shape.offset or 0) * 60
        text = f"{seconds}\x1f{label}\x1f{link}"
        self.keys[
            int.from_bytes(hashlib.blake2b(text.encode(), digest_size=8).digest(), "big")
        ] += 1

    def _local(self, shape: DateShape) -> tuple[int, int] | None:
        """(day ordinal, minute of the local day), or None with the reason counted."""
        if shape.minute is None:
            return None
        if shape.day is None:
            self.skipped_order += 1
            return None
        minute = shape.day * 1440 + shape.minute
        if shape.zone == "none" or (self.local_offset is None and shape.offset is not None):
            self.as_written += 1
        elif shape.offset is not None:
            minute += self.local_offset - shape.offset
            self.converted += 1
        else:
            self.skipped_zone += 1
            return None
        return minute // 1440, minute % 1440


# --- rendering ------------------------------------------------------------------------------


def _n(number: int) -> str:
    return f"{number:,}"


def _percent(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f}%" if whole else "0.0%"


def _names(counter: Counter, noun: str) -> dict:
    """key -> printed name: known names as is, unknown ones as `<noun N>` by rank."""
    unknown = sorted((k for k in counter if isinstance(k, tuple)), key=lambda k: -counter[k])
    names = {k: k for k in counter if isinstance(k, str)}
    names.update({k: f"<{noun} {i}>" for i, k in enumerate(unknown, 1)})
    return names


def _histogram(counter: Counter, noun: str, total: int) -> list[str]:
    names = _names(counter, noun)
    rows = sorted(((names[k], c) for k, c in counter.items()), key=lambda r: (-r[1], r[0]))
    lines = [f"  {name}  {_n(count)}  {_percent(count, total)}" for name, count in rows[:TOP]]
    if len(rows) > TOP:
        rest = sum(c for _, c in rows[TOP:])
        lines.append(f"  {_n(len(rows) - TOP)} more {noun}s not shown  {_n(rest)}")
    return lines


def _bucket_lines(scope: str, bucket: Bucket) -> list[str]:
    lines = [f"HOURS  {scope}"]
    if not bucket.days:
        return [*lines, "  no timestamps"]
    first, last = min(bucket.days), max(bucket.days)
    lines.append(
        f"  ACTIVE DAYS  {_n(len(bucket.days))}  "
        f"FIRST  {date.fromordinal(first).isoformat()}  LAST  {date.fromordinal(last).isoformat()}"
    )
    for start in range(0, 24, 6):
        counts = "  ".join(_n(c) for c in bucket.hours[start : start + 6])
        lines.append(f"  HOUR {start:02d}-{start + 5:02d}  {counts}")
    return [*lines, *_cluster_lines(scope, bucket)]


def cluster_numbers(bucket: Bucket) -> tuple[int, int, list[float], float, list[int]]:
    """(records, distinct minutes, records per distinct minute for each hour, share of records
    whose minute holds CLUSTER_MIN or more, the five largest minutes)."""
    records = sum(bucket.minutes.values())
    per_hour_records = [0] * 24
    per_hour_minutes = [0] * 24
    shared = 0
    for minute, count in bucket.minutes.items():
        hour = minute % 1440 // 60
        per_hour_records[hour] += count
        per_hour_minutes[hour] += 1
        if count >= CLUSTER_MIN:
            shared += count
    ratios = [r / m if m else 0.0 for r, m in zip(per_hour_records, per_hour_minutes, strict=True)]
    largest = sorted(bucket.minutes.values(), reverse=True)[:5]
    return records, len(bucket.minutes), ratios, shared / records if records else 0.0, largest


def _cluster_lines(scope: str, bucket: Bucket) -> list[str]:
    records, distinct, ratios, share, largest = cluster_numbers(bucket)
    lines = [
        f"CLUSTERS  {scope}  RECORDS  {_n(records)}  DISTINCT MINUTES  {_n(distinct)}",
    ]
    for start in range(0, 24, 6):
        values = "  ".join(f"{r:.1f}" for r in ratios[start : start + 6])
        lines.append(f"  PER MINUTE {start:02d}-{start + 5:02d}  {values}")
    lines.append(
        f"  SHARING A MINUTE WITH {CLUSTER_MIN - 1} OR MORE OTHERS  {share * 100:.1f}%"
        f"  LARGEST CLUSTERS  {'  '.join(_n(c) for c in largest)}"
    )
    return lines


def _unknown_names(stats: ActivityStats) -> tuple[list[str], set[str]]:
    """The unknown product names with counts, for the user's own terminal."""
    names = _names(stats.products, "product")
    unknown = sorted(
        ((k, c) for k, c in stats.products.items() if isinstance(k, tuple) and k[1]),
        key=lambda kv: (-kv[1], names[kv[0]]),
    )
    if not unknown:
        return [], set()
    lines = ["", "UNKNOWN PRODUCT NAMES  not for pasting"]
    printed: set[str] = set()
    for key, count in unknown[:100]:
        name = " ".join(key[1].split())[:80]
        printed.add(name)
        lines.append(f"  {names[key]}  {name}  {_n(count)}")
    if len(unknown) > 100:
        lines.append(f"  {_n(len(unknown) - 100)} more names not shown")
    return lines, printed


def render(stats: ActivityStats) -> tuple[list[str], set[str]]:
    """(lines, product names printed on purpose)."""
    if not stats.records:
        return [], set()
    printed: set[str] = set()
    lines = ["", "LABELS  action label of each record"]
    lines += _histogram(stats.labels, "label", stats.records)
    if stats.no_label:
        lines.append(f"  records without a label  {_n(stats.no_label)}")
    if stats.no_cell:
        lines.append(f"  records without a content cell  {_n(stats.no_cell)}")
    if len(stats.products) > 1:
        lines += ["", "PRODUCTS  product named in the caption cell"]
        lines += _histogram(stats.products, "product", stats.records)
        if stats.no_product:
            lines.append(f"  records without a product  {_n(stats.no_product)}")
    if stats.show_products:
        more, printed = _unknown_names(stats)
        lines += more
    lines += [
        "",
        "DATE SELECTION  date-shaped texts (with a time) in the first content cell",
        f"  records with exactly one  {_n(stats.dates['one'])}",
        f"  records with several  {_n(stats.dates['several'])}",
        f"  records with no  {_n(stats.dates['none'])}",
        "RULE  the record timestamp is the last date-shaped text with a time in the first "
        "content cell, chosen by shape and not by index; caption cell dates are ignored; "
        "records with no date are skipped and counted",
    ]
    zone = "as written"
    if stats.local_offset is not None:
        sign = "+" if stats.local_offset >= 0 else "-"
        hours, minutes = divmod(abs(stats.local_offset), 60)
        zone = f"converted to local offset {sign}{hours:02d}:{minutes:02d}"
    lines += [
        "",
        f"TIMESTAMPS  {zone}  converted {_n(stats.converted)}  as written {_n(stats.as_written)}"
        f"  skipped ambiguous or unknown zone {_n(stats.skipped_zone)}"
        f"  skipped unknown day month order {_n(stats.skipped_order)}",
    ]
    lines += _bucket_lines("all items", stats.total)
    if len(stats.by_product) > 1:
        names = _names(stats.products, "product")
        ranked = sorted(stats.by_product.items(), key=lambda kv: -sum(kv[1].hours))
        for key, bucket in ranked[:10]:
            lines += _bucket_lines(f"product {names[key]}", bucket)
    return lines, printed


def duplicate_lines(
    first: ActivityStats, second: ActivityStats, names: tuple[str, str]
) -> list[str]:
    """How many records of two items are equal on time, action label and hashed link."""
    if not first.keys and not second.keys:
        return []
    in_first = sum(c for k, c in first.keys.items() if k in second.keys)
    in_second = sum(c for k, c in second.keys.items() if k in first.keys)
    total_first, total_second = sum(first.keys.values()), sum(second.keys.values())
    one, two = names
    return [
        "",
        f"DUPLICATES  {one} and {two}  equal on time to the second, action label and link",
        f"  {one} records with a match  {_n(in_first)}",
        f"  {one} records unique  {_n(total_first - in_first)}",
        f"  {two} records with a match  {_n(in_second)}",
        f"  {two} records unique  {_n(total_second - in_second)}",
        f"  records without a time to the second  {_n(first.no_key)}  {_n(second.no_key)}",
    ]

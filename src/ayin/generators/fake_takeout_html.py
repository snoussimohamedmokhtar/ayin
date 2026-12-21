"""A fake Google Takeout of HTML activity pages, in English, French or Arabic. Invented data only.

Every title, search term, link, channel and class-like marker that a real page would make
private starts with "ZZ", so a test can look for it in any output. The layout follows the real
pages: one `outer-cell` per record with a header cell, a content cell (action label, link,
channel, date and time with a zone) and a caption cell. Options plant the awkward cases: zone
forms, unrecognised dates, missing parts, extra nesting, upper-case tags, unclosed tags, one
single long line.
"""

from __future__ import annotations

import random
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path

START = datetime(2026, 3, 20, 7, 0, 0)  # the clocks change on 2026-03-29 in the CET zone

MONTHS = {
    "english": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(),
    "french": "janv. févr. mars avr. mai juin juil. août sept. oct. nov. déc.".split(),
    "arabic": (
        "يناير فبراير مارس أبريل مايو يونيو يوليو أغسطس سبتمبر أكتوبر نوفمبر ديسمبر".split()
    ),
}
ACTIONS = {
    "english": {"search": "Searched for", "watch": "Watched", "use": "Used", "view": "Viewed"},
    "french": {"search": "A recherché", "watch": "A regardé", "use": "A utilisé", "view": "A vu"},
    "arabic": {"search": "بحثت عن", "watch": "شاهدت", "use": "استخدمت", "view": "عرضت"},
}
AM_PM = {"english": ("AM", "PM"), "french": None, "arabic": ("ص", "م")}
VERBS = {  # key -> (canonical English name the inspector prints, text per language)
    "search": (
        "Searched for",
        {"english": "Searched for", "french": "A recherché", "arabic": "بحثت عن"},
    ),
    "watch": ("Watched", {"english": "Watched", "french": "A regardé", "arabic": "شاهدت"}),
    "use": ("Used", {"english": "Used", "french": "A utilisé", "arabic": "استخدمت"}),
    "view": ("Viewed", {"english": "Viewed", "french": "A vu", "arabic": "عرضت"}),
    "visit": ("Visited", {"english": "Visited", "french": "A consulté", "arabic": "زرت"}),
    "install": (
        "Installed",
        {"english": "Installed", "french": "A installé", "arabic": "تم تثبيت"},
    ),
}
# product key -> (canonical English name, text per language)
PRODUCT_TEXT = {
    "Search": ("Search", {"english": "Search", "french": "Recherche", "arabic": "البحث"}),
    "YouTube": ("YouTube", {"english": "YouTube", "french": "YouTube", "arabic": "YouTube"}),
    "Maps": ("Maps", {"english": "Maps", "french": "Maps", "arabic": "الخرائط"}),
    "Gmail": ("Gmail", {"english": "Gmail", "french": "Gmail", "arabic": "Gmail"}),
    "Play": (
        "Google Play Store",
        {
            "english": "Google Play Store",
            "french": "Google Play Store",
            "arabic": "متجر Google Play",
        },
    ),
    "Android": ("Android", {"english": "Android", "french": "Android", "arabic": "Android"}),
    "Discover": ("Discover", {"english": "Discover", "french": "Découvrir", "arabic": "اكتشاف"}),
    "Ads": ("Ads", {"english": "Ads", "french": "Annonces", "arabic": "الإعلانات"}),
    "Lens": ("Lens", {"english": "Google Lens", "french": "Google Lens", "arabic": "Google Lens"}),
}
ITEM_PRODUCT = {
    "Search": "Search",
    "YouTube": "YouTube",
    "Maps": "Maps",
    "Gmail": "Gmail",
    "Play Store": "Play",
    "Android": "Android",
}
OTHER_CYCLE = ["Search", "Maps", "Discover", "Ads", "Search", "unknown"]
ARABIC_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
FOLDERS = {
    "english": {
        "activity": "My Activity",
        "youtube": "YouTube and YouTube Music",
        "history": "history",
    },
    "french": {
        "activity": "Mon activité",
        "youtube": "YouTube et YouTube Music",
        "history": "historique",
    },
}
OVERLAP_LABELS = ("My Activity YouTube", "YouTube history watch")
# (folder under My Activity, action key, label used in the truth)
ITEMS = (
    ("Search", "search", "My Activity Search"),
    ("YouTube", "watch", "My Activity YouTube"),
    ("Maps", "view", "My Activity Maps"),
    ("Gmail", "view", "My Activity Gmail"),
    ("Play Store", "use", "My Activity Play Store"),
    ("Android", "use", "My Activity Android"),
)


@dataclass
class HtmlTruth:
    records: dict[str, int] = field(default_factory=dict)  # item label -> records written
    unrecognised: dict[str, int] = field(default_factory=dict)  # records whose date is garbled
    distinct_days: dict[str, int] = field(default_factory=dict)
    zones: dict[str, int] = field(default_factory=dict)  # zone form -> dates, all items
    labels: dict[str, dict[str, int]] = field(default_factory=dict)  # item -> printed label -> n
    products: dict[str, dict[str, int]] = field(default_factory=dict)  # item -> product -> n
    dates: dict[str, dict[str, int]] = field(default_factory=dict)  # item -> one/several/none
    hours: dict[str, list[int]] = field(default_factory=dict)  # item -> 24 counts, local time
    days: dict[str, tuple[str, str, int]] = field(default_factory=dict)  # first, last, active
    skipped_zone: dict[str, int] = field(default_factory=dict)
    local_minutes: dict[str, Counter] = field(default_factory=dict)  # item -> minute -> records
    overlap: int = 0
    files: int = 0
    root: Path | None = None
    zips: list[Path] = field(default_factory=list)


def _zone(moment: datetime, form: str, language: str) -> str:
    cest = 3 <= moment.month <= 10 and not (moment.month == 3 and moment.day < 29)
    if form == "abbrev":
        return "CEST" if cest else "CET"
    if form == "offset":
        hours = "+02:00" if cest else "+01:00"
        return f"غرينتش{hours}" if language == "arabic" else f"UTC{hours}"
    if form == "ambiguous":
        return "IST"
    return ""


def format_date(moment: datetime, language: str, zone: str, *, narrow_space: bool = False) -> str:
    month = MONTHS[language][moment.month - 1]
    markers = AM_PM[language]
    if markers is None:
        clock = f"{moment:%H:%M:%S}"
    else:
        hour = moment.hour % 12 or 12
        space = "\u202f" if narrow_space else " "
        clock = f"{hour}:{moment:%M:%S}{space}{markers[moment.hour >= 12]}"
    if language == "english":
        text = f"{month} {moment.day}, {moment.year}, {clock}"
    elif language == "french":
        text = f"{moment.day} {month} {moment.year}, {clock}"
    else:
        text = f"{moment.day} {month} {moment.year}، {clock}".translate(ARABIC_DIGITS)
    return f"{text} {zone}".strip() if zone else text


def _record(
    n: int,
    item: str,
    action: str,
    when: str,
    *,
    with_content: bool,
    unclosed: bool,
    marker_class: bool,
    product: str,
    title_date: str = "",
    caption_date: str = "",
) -> str:
    close_p = "" if unclosed else "</p>"  # a browser closes a paragraph by itself
    close_div = "</div>"
    extra = " ZZwrapper" if marker_class else ""
    body = ""
    if with_content:
        body = (
            f'{action}&nbsp;<a href="https://ZZhost{n % 5}.example/ZZPATH{n}?q=ZZQUERY{n}">'
            f"ZZTITLE{n} &amp; more</a><br>"
            f'<a href="https://ZZhost.example/channel/ZZCH{n % 7}">ZZCHANNEL{n % 7}</a><br>'
        )
        if title_date:
            body += f"{title_date}<br>"
    caption = f"{caption_date}<br>" if caption_date else ""
    return (
        f'<div class="outer-cell mdl-cell mdl-cell--12-col mdl-shadow--2dp{extra}">'
        f'<div class="mdl-grid"><div class="header-cell mdl-cell mdl-cell--12-col">'
        f'<p class="mdl-typography--title">{item}<br>{close_p}{close_div}'
        f'<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1">'
        f"{body}{when}<br>{close_div}"
        f'<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1 '
        f'mdl-typography--text-right">{close_div}'
        f'<div class="content-cell mdl-cell mdl-cell--12-col mdl-typography--caption">'
        f"<b>Products:</b><br>&emsp;{product}<br>{caption}<b>Why is this here?</b><br>"
        f"&emsp;This activity was saved to your Google Account because ZZREASON{n}.<br>"
        f"{close_div}</div></div>"
    )


def page(
    item: str,
    action_key: str,
    count: int,
    rng: random.Random,
    *,
    language: str,
    zone_form: str,
    unrecognised: int,
    missing_content: int,
    extra_layer: bool,
    upper: bool,
    unclosed: bool,
    one_line: bool,
    narrow_space: bool,
    days: int,
    truth: HtmlTruth,
    label: str,
    mix_labels: bool,
    unknown_labels: int,
    mixed_products: bool,
    several_dates: int,
    caption_dates: bool,
    local_offset: int,
    overlap: int,
    batch_clusters: int,
    batch_size: int,
    batch_hours: tuple[int, ...],
) -> str:
    chunks = []
    days_seen = set()
    labels: dict[str, int] = {}
    products: dict[str, int] = {}
    dates = {"one": 0, "several": 0, "none": 0}
    hours = [0] * 24
    minutes: Counter = Counter()
    active: set = set()
    skipped = 0
    unknown_seen = 0
    for n in range(count):
        moment = START + timedelta(days=rng.randrange(days), minutes=rng.randrange(1440))
        if overlap and label in OVERLAP_LABELS and n < overlap:
            other = random.Random(900 + n)
            moment = START + timedelta(days=other.randrange(days), seconds=other.randrange(86400))
        elif n < batch_clusters * batch_size:
            group = n // batch_size  # a batch: many records in one exact minute
            hour = batch_hours[group % len(batch_hours)]
            moment = datetime.combine(START.date() + timedelta(days=group), time(hour, 7, n % 60))
        form = zone_form if zone_form != "mixed" else ("abbrev", "offset", "none")[n % 3]
        zone = _zone(moment, form, language)
        verb = action_key
        if mix_labels and n % 4 == 1:
            verb = "visit"
        elif mix_labels and n % 7 == 2:
            verb = "install"
        printed_label = VERBS[verb][0]
        action_text = VERBS[verb][1][language]
        if unknown_labels and n % 6 == 3 and unknown_seen < unknown_labels:
            unknown_seen += 1
            printed_label, action_text = "unknown", f"ZZVerb{n % 3}"
        if n >= missing_content:
            labels[printed_label] = labels.get(printed_label, 0) + 1
        key = ITEM_PRODUCT.get(item, "Search")
        if mixed_products:
            key = OTHER_CYCLE[n % len(OTHER_CYCLE)]
        if key == "unknown":
            product_text, product_name = f"ZZProduct{n // 6 % 2}", "unknown"
        else:
            product_name, product_text = PRODUCT_TEXT[key][0], PRODUCT_TEXT[key][1][language]
        products[product_name] = products.get(product_name, 0) + 1
        several = n >= count - several_dates and n >= unrecognised and n >= missing_content
        title_date = format_date(START - timedelta(days=900), language, "") if several else ""
        caption_date = (
            format_date(START - timedelta(days=500), language, "") if caption_dates else ""
        )
        if n < unrecognised:
            when = f"ZZ date unknown {n}"
        else:
            when = format_date(moment, language, zone, narrow_space=narrow_space)
            days_seen.add(moment.date())
            key = "offset" if form == "offset" else zone or "none"
            truth.zones[key] = truth.zones.get(key, 0) + 1
            dates["several" if several and title_date else "one"] += 1
            if form == "ambiguous":
                skipped += 1
            else:
                cest = zone in ("CEST",) or zone.endswith("+02:00")
                shift = 0 if form == "none" else (120 if cest else 60)
                local = moment - timedelta(minutes=shift) + timedelta(minutes=local_offset)
                if form == "none":
                    local = moment
                hours[local.hour] += 1
                minutes[(local - datetime(2000, 1, 1)) // timedelta(minutes=1)] += 1
                active.add(local.date())
        if n < unrecognised:
            dates["none"] += 1
        chunks.append(
            _record(
                n,
                item,
                action_text,
                when,
                with_content=n >= missing_content,
                unclosed=unclosed,
                marker_class=n % 5 == 0,
                product=product_text,
                title_date=title_date,
                caption_date=caption_date,
            )
        )
    truth.labels[label] = labels
    truth.products[label] = products
    truth.dates[label] = dates
    truth.hours[label] = hours
    truth.local_minutes[label] = minutes
    truth.skipped_zone[label] = skipped
    if active:
        truth.days[label] = (min(active).isoformat(), max(active).isoformat(), len(active))
    truth.records[label] = count
    truth.unrecognised[label] = unrecognised
    truth.distinct_days[label] = len(days_seen)
    body = ("" if one_line else "\n").join(chunks)
    if extra_layer:
        body = f'<div class="mdl-layout ZZlayer"><div ZZattr="x">{body}</div></div>'
    text = (
        '<html lang="en"><head><meta charset="UTF-8"><title>ZZ My Activity</title>'
        "<style>.ZZhidden{display:none}</style><script>var ZZsecret = 1;</script></head>"
        f'<body><div class="mdl-grid">{body}</div></body></html>'
    )
    if upper:
        text = text.replace("<div", "<DIV").replace("</div", "</DIV").replace("<a ", "<A ")
    return text


def build(
    out_dir: Path,
    *,
    language: str = "english",
    folders: str = "english",
    as_folder: bool = False,
    count: int = 40,
    days: int = 40,
    zone_form: str = "abbrev",
    unrecognised: int = 0,
    missing_content: int = 0,
    extra_layer: bool = False,
    upper: bool = False,
    unclosed: bool = False,
    one_line: bool = False,
    narrow_space: bool = False,
    mix_labels: bool = False,
    unknown_labels: int = 0,
    other_item: bool = False,
    several_dates: int = 0,
    caption_dates: bool = False,
    local_offset: int = 60,
    overlap: int = 0,
    batch_clusters: int = 0,
    batch_size: int = 8,
    batch_hours: tuple[int, ...] = (4, 10, 16, 22),
    seed: int = 5,
) -> HtmlTruth:
    """Write an HTML Takeout into `out_dir`: one zip, or (with `as_folder`) an extracted tree."""
    rng = random.Random(seed)
    names = FOLDERS[folders]
    truth = HtmlTruth()
    files: dict[str, str] = {}
    options = {
        "language": language,
        "zone_form": zone_form,
        "unrecognised": unrecognised,
        "missing_content": missing_content,
        "extra_layer": extra_layer,
        "upper": upper,
        "unclosed": unclosed,
        "one_line": one_line,
        "narrow_space": narrow_space,
        "days": days,
        "truth": truth,
        "mix_labels": mix_labels,
        "unknown_labels": unknown_labels,
        "several_dates": several_dates,
        "caption_dates": caption_dates,
        "local_offset": local_offset,
        "overlap": overlap,
        "batch_clusters": batch_clusters,
        "batch_size": batch_size,
        "batch_hours": batch_hours,
    }
    truth.overlap = overlap
    for folder, action, label in ITEMS:
        files[f"Takeout/{names['activity']}/{folder}/MyActivity.html"] = page(
            folder, action, count, rng, label=label, mixed_products=False, **options
        )
    if other_item:
        files[f"Takeout/{names['activity']}/ZZFolder/MyActivity.html"] = page(
            "ZZFolder", "use", count, rng, label="My Activity other", mixed_products=True, **options
        )
    for name, action, label in (
        ("watch-history.html", "watch", "YouTube history watch"),
        ("search-history.html", "search", "YouTube history search"),
    ):
        files[f"Takeout/{names['youtube']}/{names['history']}/{name}"] = page(
            "YouTube", action, count, rng, label=label, mixed_products=False, **options
        )
    truth.files = len(files)
    out_dir.mkdir(parents=True, exist_ok=True)
    if as_folder:
        for name, text in files.items():
            target = out_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        truth.root = out_dir / "Takeout"
        return truth
    path = out_dir / "takeout-20260901T000000Z-001.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in sorted(files.items()):
            archive.writestr(name, text.encode("utf-8"))
    truth.zips.append(path)
    return truth

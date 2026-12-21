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
from dataclasses import dataclass, field
from datetime import datetime, timedelta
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
    return (
        f'<div class="outer-cell mdl-cell mdl-cell--12-col mdl-shadow--2dp{extra}">'
        f'<div class="mdl-grid"><div class="header-cell mdl-cell mdl-cell--12-col">'
        f'<p class="mdl-typography--title">{item}<br>{close_p}{close_div}'
        f'<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1">'
        f"{body}{when}<br>{close_div}"
        f'<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1 '
        f'mdl-typography--text-right">{close_div}'
        f'<div class="content-cell mdl-cell mdl-cell--12-col mdl-typography--caption">'
        f"<b>Products:</b><br>&emsp;{item}<br><b>Why is this here?</b><br>"
        f"&emsp;This activity was saved to your Google Account because ZZREASON{n}.<br>"
        f"{close_div}</div></div>"
    )


def page(
    item: str,
    action: str,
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
) -> str:
    chunks = []
    days_seen = set()
    for n in range(count):
        moment = START + timedelta(days=rng.randrange(days), minutes=rng.randrange(1440))
        form = zone_form if zone_form != "mixed" else ("abbrev", "offset", "none")[n % 3]
        zone = _zone(moment, form, language)
        if n < unrecognised:
            when = f"ZZ date unknown {n}"
        else:
            when = format_date(moment, language, zone, narrow_space=narrow_space)
            days_seen.add(moment.date())
            key = "offset" if form == "offset" else zone or "none"
            truth.zones[key] = truth.zones.get(key, 0) + 1
        chunks.append(
            _record(
                n,
                item,
                action,
                when,
                with_content=n >= missing_content,
                unclosed=unclosed,
                marker_class=n % 5 == 0,
            )
        )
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
    }
    actions = ACTIONS[language]
    for folder, action, label in ITEMS:
        files[f"Takeout/{names['activity']}/{folder}/MyActivity.html"] = page(
            folder, actions[action], count, rng, label=label, **options
        )
    for name, action, label in (
        ("watch-history.html", "watch", "YouTube history watch"),
        ("search-history.html", "search", "YouTube history search"),
    ):
        files[f"Takeout/{names['youtube']}/{names['history']}/{name}"] = page(
            "YouTube", actions[action], count, rng, label=label, **options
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

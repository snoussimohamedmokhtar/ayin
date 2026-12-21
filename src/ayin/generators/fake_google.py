"""A fake Google account's activity, written as JSON and as HTML. Invented data only.

The same list of invented events can be written in both formats (two different Takeouts of
one account), so tests can check that the formats and overlapping exports never duplicate.
Everything a real export would make private starts with "ZZ" (search terms, titles, channels,
prompts, app names, links), except the domains of visited pages, which are kept in clear by the
program and are therefore plain invented names.

Layout follows the real Takeout: `Takeout/My Activity/<product>/MyActivity.json|html`,
`Takeout/YouTube and YouTube Music/history/watch-history.json|html`,
`Takeout/Chrome/BrowserHistory.json`.
Planted on purpose: Ads, Maps and Gmail records, location fields, unknown verbs and products,
Gemini prompts, YouTube ads, the same YouTube events in two files, apps in "Used".
"""

from __future__ import annotations

import json
import random
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote_plus

from ayin.generators import fake_takeout_html as html_gen

BASE = datetime(2026, 4, 1, 6, 0, 0, tzinfo=UTC)
DOMAINS = ("news-demo.example", "shop-demo.example.com", "blog.demo-site.example.org")
APPS = ("WhatsApp", "Instagram", "ZZGame One", "ZZUnknownApp", "YouTube", "Spotify")
FOLDERS = {
    "english": {"activity": "My Activity", "youtube": "YouTube and YouTube Music", "h": "history"},
    "french": {
        "activity": "Mon activité",
        "youtube": "YouTube et YouTube Music",
        "h": "historique",
    },
}
# product key -> My Activity folder (None: no folder of its own, it lands in "other")
FOLDER_OF = {
    "Search": "Search",
    "YouTube": "YouTube",
    "Play": "Play Store",
    "Android": "Android",
    "Maps": "Maps",
    "Gmail": "Gmail",
    "Gemini": "Gemini Apps",
    "Ads": "Ads",
    "Unknown": "ZZ Folder",
    "Analytics": "Google Analytics",
    "Images": "Images",
    "AIMode": "AI Mode",
    "Help": "Help",
}
PRODUCT_NAME = {
    **{key: value[1] for key, value in html_gen.PRODUCT_TEXT.items()},
    "Gemini": {"english": "Gemini Apps", "french": "Applications Gemini", "arabic": "Gemini Apps"},
    "Unknown": {"english": "ZZProduct", "french": "ZZProduct", "arabic": "ZZProduct"},
    "Analytics": {
        "english": "Google Analytics",
        "french": "Google Analytics",
        "arabic": "تحليلات Google",
    },
    "Images": {"english": "Images", "french": "Images", "arabic": "الصور"},
    "AIMode": {"english": "AI Mode", "french": "Mode IA", "arabic": "وضع الذكاء الاصطناعي"},
    "Help": {"english": "Help", "french": "Aide", "arabic": "المساعدة"},
}
VERB_TEXT = {
    **{key: value[1] for key, value in html_gen.VERBS.items()},
    "prompt": {"english": "Prompted", "french": "A envoyé la requête", "arabic": "أرسلت طلبا"},
    "unknown": {"english": "ZZVerb", "french": "ZZVerb", "arabic": "ZZVerb"},
}
# a made-up wording set ("invented"): none of these words is in the verb table; the dates and
# product names stay English
INVENTED_VERBS = {
    "search": "Zorbed",
    "watch": "Glimmed",
    "use": "Blorped",
    "view": "Plinked",
    "visit": "Wandered into",
    "prompt": "Whispered to",
    "unknown": "ZZVerb",
}
ADS_TEXT = {
    "english": "From Google Ads",
    "french": "Provenant de Google Ads",
    "arabic": "من Google Ads",
}


@dataclass(frozen=True)
class Item:
    product: str  # a key of FOLDER_OF
    verb: str  # a key of VERB_TEXT
    text: str  # search term, page title, app name, prompt
    url: str | None
    channel: str | None
    utc: datetime
    ads: bool = False


@dataclass
class GoogleTruth:
    """What the account holds after the import: distinct events by type, and the rest."""

    items: list[Item] = field(default_factory=list)
    events: Counter = field(default_factory=Counter)  # type -> distinct events
    skipped: Counter = field(default_factory=Counter)  # reason -> records
    chrome: int = 0
    not_opened: int = 0
    files: int = 0
    zips: list[Path] = field(default_factory=list)
    root: Path | None = None


EVENT_OF = {
    ("Search", "search"): "search",
    ("Search", "visit"): "visit",
    ("YouTube", "watch"): "youtube_watch",
    ("YouTube", "search"): "youtube_search",
    ("Play", "use"): "app_use",
    ("Android", "use"): "app_use",
    ("Gemini", "prompt"): "ai_prompt",
    ("Analytics", "visit"): "site_activity",
    ("Images", "search"): "search",
    ("AIMode", "prompt"): "ai_prompt",
}


def make_items(
    seed: int, count: int, days: int, start: datetime = BASE, extras: bool = False
) -> list[Item]:
    """`count` events of every kind, all different, on `days` days (seconds are not zero)."""
    rng = random.Random(seed)
    items: list[Item] = []

    def when() -> datetime:
        return start + timedelta(days=rng.randrange(days), seconds=rng.randrange(86400))

    for n in range(count):
        items.append(
            Item(
                "Search",
                "search",
                f"ZZquery {seed} {n}",
                f"https://www.google.com/search?q={quote_plus(f'ZZquery {seed} {n}')}",
                None,
                when(),
            )
        )
        host = DOMAINS[n % len(DOMAINS)]
        items.append(
            Item(
                "Search",
                "visit",
                f"ZZpage title {seed} {n}",
                f"https://{host}/ZZpath{seed}{n}?id={n}",
                None,
                when(),
            )
        )
        items.append(
            Item(
                "YouTube",
                "watch",
                f"ZZvideo {seed} {n}",
                f"https://www.youtube.com/watch?v=ZZv{seed:02d}{n:05d}",
                f"ZZchannel{n % 7}",
                when(),
            )
        )
        items.append(
            Item(
                "YouTube",
                "search",
                f"ZZyt query {seed} {n}",
                "https://www.youtube.com/results?search_query="
                + quote_plus(f"ZZyt query {seed} {n}"),
                None,
                when(),
            )
        )
        app = APPS[n % len(APPS)]
        items.append(Item("Play", "use", app, None, None, when()))
        items.append(Item("Android", "use", app, None, None, when()))
        items.append(Item("Gemini", "prompt", f"ZZprompt secret {seed} {n}", None, None, when()))
        # left out on purpose
        items.append(
            Item(
                "YouTube",
                "watch",
                f"ZZad video {seed} {n}",
                f"https://www.youtube.com/watch?v=ZZa{seed:02d}{n:05d}",
                "ZZadchannel",
                when(),
                True,
            )
        )
        items.append(Item("Ads", "use", f"ZZad {seed} {n}", None, None, when()))
        items.append(Item("Maps", "search", f"ZZplace {seed} {n}", None, None, when()))
        items.append(Item("Gmail", "search", f"ZZmail {seed} {n}", None, None, when()))
        items.append(Item("Search", "unknown", f"ZZother {seed} {n}", None, None, when()))
        items.append(Item("Unknown", "use", f"ZZthing {seed} {n}", None, None, when()))
    if extras:
        for n in range(count):
            items.append(
                Item(
                    "Analytics",
                    "visit",
                    f"ZZsite page {seed} {n}",
                    f"https://my-site.example/ZZpage{seed}{n}",
                    None,
                    when(),
                )
            )
            items.append(Item("Images", "search", f"ZZimage query {seed} {n}", None, None, when()))
            items.append(Item("Images", "view", f"ZZimage seen {seed} {n}", None, None, when()))
            items.append(
                Item("AIMode", "prompt", f"ZZaimode secret {seed} {n}", None, None, when())
            )
            items.append(Item("Help", "use", f"ZZhelp {seed} {n}", None, None, when()))
    return items


def _truth_for(items: list[Item], chrome: list[tuple[str, datetime]]) -> GoogleTruth:
    truth = GoogleTruth(items=items, chrome=len(chrome))
    seen: set[tuple] = set()
    for item in items:
        event = EVENT_OF.get((item.product, item.verb))
        if item.product in ("Maps", "Gmail"):
            truth.not_opened += 1  # their folders are never opened
        elif item.ads:
            truth.skipped["ads"] += 2  # in My Activity and in the YouTube history file
        elif item.product in ("Ads", "Help"):
            truth.skipped["excluded product"] += 1
        elif item.product == "Unknown":
            truth.skipped["unknown product"] += 1
        elif event is None:
            truth.skipped["other verb"] += 1
        else:
            key = (event, item.utc, item.text if event != "ai_prompt" else "")
            if key not in seen:
                seen.add(key)
                truth.events[event] += 1
    if chrome:
        truth.events["chrome_visit"] = len({(u, t) for u, t in chrome})
    return truth


def chrome_visits(seed: int, count: int, days: int, items: list[Item] | None = None):
    """Chrome history: some of the visits seen in My Activity (same link), some only here."""
    rng = random.Random(seed + 1000)
    visits: list[tuple[str, datetime]] = []
    seen_visits = [i for i in (items or []) if i.verb == "visit" and i.product == "Search"]
    for n in range(count):
        if seen_visits and n % 2 == 0:
            item = seen_visits[(n // 2) % len(seen_visits)]
            visits.append((item.url, item.utc + timedelta(seconds=rng.randrange(0, 60))))
        else:
            when = BASE + timedelta(days=rng.randrange(days), seconds=rng.randrange(86400))
            visits.append((f"https://{DOMAINS[n % 3]}/ZZchrome{seed}{n}", when))
    return visits


# --- JSON -------------------------------------------------------------------------------


def _verb_text(item: Item, language: str) -> str:
    if language == "invented":
        return INVENTED_VERBS[item.verb]
    return VERB_TEXT[item.verb][language]


def _json_record(item: Item, language: str) -> dict:
    verb = _verb_text(item, language)
    language = "english" if language == "invented" else language
    name = PRODUCT_NAME[item.product][language]
    record = {
        "header": name,
        "title": f"{verb} {item.text}",
        "time": item.utc.strftime("%Y-%m-%dT%H:%M:%S.123Z"),
        "products": [name],
        "activityControls": ["Web & App Activity"],
        "locationInfos": [{"name": "ZZlocation", "url": "https://maps.example/ZZplace"}],
    }
    if item.url:
        record["titleUrl"] = item.url
    if item.channel:
        record["subtitles"] = [{"name": item.channel, "url": "https://www.youtube.com/channel/ZZ"}]
    if item.ads:
        record["details"] = [{"name": ADS_TEXT[language]}]
    return record


def _files_for(items: list[Item], names: dict[str, str]) -> dict[str, list[Item]]:
    """Which file each item goes to: its My Activity folder, plus YouTube's history files."""
    files: dict[str, list[Item]] = {}
    for item in items:
        folder = FOLDER_OF[item.product]
        path = f"{names['activity']}/{folder}/MyActivity"
        files.setdefault(path, []).append(item)
        if item.product == "YouTube":
            kind = "watch-history" if item.verb == "watch" else "search-history"
            files.setdefault(f"{names['youtube']}/{names['h']}/{kind}", []).append(item)
    return files


def write_json(
    out: Path, truth: GoogleTruth, chrome, *, language="english", folders="english", part=1
) -> Path:
    names = FOLDERS[folders]
    members: dict[str, str] = {}
    for path, items in _files_for(truth.items, names).items():
        members[f"Takeout/{path}.json"] = json.dumps([_json_record(i, language) for i in items])
    if chrome:
        members["Takeout/Chrome/BrowserHistory.json"] = json.dumps(
            {
                "Browser History": [
                    {
                        "page_transition": "LINK",
                        "title": f"ZZchrome title {n}",
                        "url": url,
                        "client_id": "ZZclient",
                        "time_usec": int(when.timestamp()) * 1_000_000 + 123456,
                    }
                    for n, (url, when) in enumerate(chrome)
                ]
            }
        )
    return _zip(out, members, part)


# --- HTML -------------------------------------------------------------------------------


def local_time(utc: datetime) -> datetime:
    """The wall clock of the CET/CEST zone at `utc` (naive), by the generator's own rule."""
    summer = 3 <= utc.month <= 10 and not (utc.month == 3 and utc.day < 29)
    return (utc + timedelta(minutes=120 if summer else 60)).replace(tzinfo=None)


def _html_record(item: Item, language: str, zone_form: str, *, narrow_space: bool) -> str:
    verb = _verb_text(item, language)
    language = "english" if language == "invented" else language
    local = local_time(item.utc)
    zone = html_gen._zone(local, zone_form, language)
    when = html_gen.format_date(local, language, zone, narrow_space=narrow_space)
    name = PRODUCT_NAME[item.product][language]
    if item.url:
        body = f'{verb}&nbsp;<a href="{item.url}">{item.text}</a><br>'
    else:
        body = f"{verb}&nbsp;{item.text}<br>"
    if item.channel:
        body += f'<a href="https://www.youtube.com/channel/ZZ">{item.channel}</a><br>'
    details = f"<b>Details:</b><br>&emsp;{ADS_TEXT[language]}<br>" if item.ads else ""
    return (
        '<div class="outer-cell mdl-cell mdl-cell--12-col mdl-shadow--2dp">'
        '<div class="mdl-grid"><div class="header-cell mdl-cell mdl-cell--12-col">'
        f'<p class="mdl-typography--title">{name}<br></p></div>'
        '<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1">'
        f"{body}{when}<br></div>"
        '<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1 '
        'mdl-typography--text-right"></div>'
        '<div class="content-cell mdl-cell mdl-cell--12-col mdl-typography--caption">'
        f"<b>Products:</b><br>&emsp;{name}<br>{details}"
        "<b>Why is this here?</b><br>&emsp;This activity was saved to your Google Account "
        "because ZZREASON.<br></div></div></div>"
    )


def write_html(
    out: Path,
    truth: GoogleTruth,
    *,
    language="english",
    folders="english",
    zone_form="abbrev",
    narrow_space=False,
    part=1,
) -> Path:
    names = FOLDERS[folders]
    members: dict[str, str] = {}
    for path, items in _files_for(truth.items, names).items():
        body = "\n".join(
            _html_record(i, language, zone_form, narrow_space=narrow_space) for i in items
        )
        members[f"Takeout/{path}.html"] = (
            '<html><head><meta charset="UTF-8"><title>ZZ My Activity</title></head>'
            f'<body><div class="mdl-grid">{body}</div></body></html>'
        )
    return _zip(out, members, part)


def _zip(out: Path, members: dict[str, str], part: int) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"takeout-20261220T000000Z-{part:03d}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in sorted(members.items()):
            archive.writestr(name, text.encode("utf-8"))
    return path


def build(
    out: Path,
    *,
    fmt: str = "json",
    seed: int = 1,
    count: int = 12,
    days: int = 60,
    language: str = "english",
    folders: str = "english",
    zone_form: str = "abbrev",
    chrome_count: int = 0,
    narrow_space: bool = False,
    items: list[Item] | None = None,
    extras: bool = False,
    email: str | None = None,
    profile_layout: str = "plain",
    account_folder: bool = False,
) -> GoogleTruth:
    """Write one fake export (a zip) of `fmt` ("json" or "html") and return the truth."""
    items = items if items is not None else make_items(seed, count, days, extras=extras)
    chrome = chrome_visits(seed, chrome_count, days, items) if chrome_count else []
    truth = _truth_for(items, chrome)
    if fmt == "json":
        path = write_json(out, truth, chrome, language=language, folders=folders)
    else:
        path = write_html(
            out,
            truth,
            language=language,
            folders=folders,
            zone_form=zone_form,
            narrow_space=narrow_space,
        )
    if email is not None or account_folder:
        _add_profile(path, email, profile_layout, account_folder)
    truth.zips.append(path)
    return truth


def _add_profile(path: Path, email: str | None, layout: str, account_folder: bool) -> None:
    """A Profile JSON (e-mail, name, gender, all planted) and, on request, an Account folder."""
    with zipfile.ZipFile(path, "a", zipfile.ZIP_DEFLATED) as archive:
        if email is not None:
            profile = {
                "name": {"givenName": "ZZGiven", "familyName": "ZZFamily"},
                "gender": {"type": "ZZgender"},
                "birthday": {"year": 1999},
                "emails": [{"value": email}, {"value": "ZZother@elsewhere.example"}],
            }
            if layout == "empty-emails":
                profile["emails"] = []
            elif layout == "no-emails":
                del profile["emails"]
            elif layout == "wrapped":
                profile = [profile]  # an extra array layer
            archive.writestr("Takeout/Profile/Profile.json", json.dumps(profile))
        if account_folder:
            archive.writestr(
                "Takeout/Google Account/ZZ.SubscriberInfo.json", json.dumps({"ip": "ZZ10.0.0.1"})
            )

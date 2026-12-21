"""A fake Google Takeout, as zip files. Invented data only.

Every name and value that a real export would make private starts with "ZZ" (titles, channel
names, search terms, urls, album and file names, mail text), so a test can look for that marker
in any output. Layout follows the real Takeout: `Takeout/<product folder>/...`, split over
several zip parts; some history exists only as HTML.

`style` changes the folder names the way the account language would: "english", "french"
(translated product folders) or "upper" (odd casing).
"""

from __future__ import annotations

import json
import random
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

START = datetime(2026, 9, 1, 8, 0, 0)

NAMES = {
    "english": {
        "youtube": "YouTube and YouTube Music",
        "history": "history",
        "activity": "My Activity",
        "search": "Search",
        "chrome": "Chrome",
        "fit": "Fit",
        "photos": "Google Photos",
        "drive": "Drive",
        "mail": "Mail",
        "location": "Location History (Timeline)",
        "profile": "Profile",
        "account": "Google Account",
    },
    "french": {
        "youtube": "YouTube et YouTube Music",
        "history": "historique",
        "activity": "Mon activité",
        "search": "Recherche",
        "chrome": "Chrome",
        "fit": "Fit",
        "photos": "Google Photos",
        "drive": "Drive",
        "mail": "Messagerie",
        "location": "Historique des positions",
        "profile": "Profil",
        "account": "Compte Google",
    },
}
NAMES["upper"] = {k: v.upper() for k, v in NAMES["english"].items()}


@dataclass
class Truth:
    """What was planted, for tests."""

    watch_records: int = 0
    search_records: int = 0
    activity_records: int = 0
    chrome_records: int = 0
    fit_files: int = 0
    members: int = 0
    html_only: list[str] = field(default_factory=list)  # item labels the report should list
    days_of_watch: int = 0
    at_names: int = 0  # member names with an @ sign (the account name sits in them)
    zips: list[Path] = field(default_factory=list)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _activity_records(rng: random.Random, count: int, kind: str, days: int) -> list[dict]:
    records = []
    for i in range(count):
        moment = START + timedelta(days=rng.randrange(days), minutes=rng.randrange(1440))
        record = {
            "header": "YouTube",
            "title": f"{kind} ZZTITLE{i}",
            "titleUrl": f"https://www.youtube.com/watch?v=ZZVID{i}",
            "time": _stamp(moment),
            "products": ["YouTube"],
            "activityControls": ["YouTube watch history"],
        }
        if i % 3:  # the channel is missing on some records
            record["subtitles"] = [
                {"name": f"ZZCHANNEL{i % 7}", "url": f"https://www.youtube.com/channel/ZZCH{i % 7}"}
            ]
        if i % 11 == 0:
            record["details"] = [{"name": "From Google Ads"}]
        records.append(record)
    return records


def build(
    out_dir: Path,
    *,
    style: str = "english",
    top: str | None = "Takeout",
    drop_part: int | None = None,
    seed: int = 7,
    watch: int = 60,
    days: int = 40,
) -> Truth:
    """Write the zip parts into `out_dir` and return what they hold."""
    rng = random.Random(seed)
    n = NAMES[style]
    truth = Truth()
    prefix = f"{top}/" if top else ""
    parts: dict[int, dict[str, bytes]] = {1: {}, 2: {}, 3: {}}

    def put(part: int, name: str, data: str | bytes) -> None:
        parts[part][prefix + name] = data.encode() if isinstance(data, str) else data

    youtube = f"{n['youtube']}/{n['history']}"
    watched = _activity_records(rng, watch, "Watched", days)
    put(1, f"{youtube}/watch-history.json", json.dumps(watched))
    truth.watch_records = len(watched)
    truth.days_of_watch = len({r["time"][:10] for r in watched})
    searched = _activity_records(rng, 30, "Searched for", days)
    put(1, f"{youtube}/search-history.json", json.dumps(searched))
    truth.search_records = len(searched)
    put(
        1,
        f"{n['youtube']}/playlists/ZZPLAYLIST-videos.csv",
        "Video ID,Playlist video creation timestamp\n"
        + "".join(f"ZZVID{i},{_stamp(START + timedelta(days=i))}\n" for i in range(12)),
    )
    put(
        1,
        f"{n['youtube']}/subscriptions/subscriptions.csv",
        "Channel ID,Channel URL,Channel title\n"
        + "".join(
            f"ZZCH{i},https://www.youtube.com/channel/ZZCH{i},ZZCHANNEL{i}\n" for i in range(5)
        ),
    )
    activity = _activity_records(rng, 20, "Watched", days)
    put(1, f"{n['activity']}/YouTube/MyActivity.json", json.dumps(activity))
    truth.activity_records = len(activity)
    put(1, f"{n['activity']}/{n['search']}/MyActivity.html", "<html>ZZSEARCHTERM</html>")
    truth.html_only.append("My Activity Search")
    chrome = [
        {
            "favicon_url": f"https://ZZsite{i % 4}.example/favicon.ico",
            "page_transition": "LINK",
            "title": f"ZZPAGE{i}",
            "url": f"https://ZZsite{i % 4}.example/ZZPATH{i}?q=ZZQUERY{i}",
            "client_id": "ZZCLIENT",
            "time_usec": 1_790_000_000_000_000 + i * 3_600_000_000,
        }
        for i in range(40)
    ]
    put(1, f"{n['chrome']}/History.json", json.dumps({"Browser History": chrome}))
    truth.chrome_records = len(chrome)
    put(1, f"{n['chrome']}/Bookmarks.html", "<html>ZZBOOKMARK</html>")
    put(1, f"{n['photos']}/ZZALBUM Alice/IMG_0001.jpg", b"\xff\xd8ZZPHOTO")
    put(1, f"{n['photos']}/ZZALBUM Alice/IMG_0001.jpg.json", '{"title": "ZZPHOTO"}')
    put(1, f"{n['drive']}/ZZDRIVEDOC.docx", b"PKZZDOC")
    put(1, "archive_browser.html", "<html>ZZINDEX</html>")

    for day in range(2):
        rows = "".join(
            f"2026-09-0{day + 1}T{hour:02d}:00:00.000+01:00,"
            f"2026-09-0{day + 1}T{hour:02d}:15:00.000+01:00,{rng.randrange(40)},"
            f"{rng.randrange(900)},{rng.randrange(60)},{60 + rng.randrange(30)},ZZLAT\n"
            for hour in range(0, 24, 3)
        )
        put(
            2,
            f"{n['fit']}/Daily activity metrics/2026-09-0{day + 1}.csv",
            "Start time,End time,Step count,Calories (kcal),Move Minutes count,"
            "Average heart rate (bpm),Low latitude (deg)\n" + rows,
        )
        truth.fit_files += 1
    put(
        2, f"{n['mail']}/All mail Including Spam and Trash.mbox", "From ZZSENDER\nSubject: ZZMAIL\n"
    )
    put(2, f"{n['location']}/Records.json", '{"locations": [{"latitudeE7": 123456789}]}')
    put(2, "ZZSECRETFOLDER/notes.json", '{"ZZNOTE": "ZZSECRETVALUE"}')
    put(3, f"{n['youtube']}/ZZLATE.txt", "ZZTEXT")
    profile = {
        "name": {"givenName": "ZZGiven", "familyName": "ZZFamily", "formattedName": "ZZ Name"},
        "displayName": "ZZDisplay",
        "emails": [{"value": "zzuser@example.com", "type": "primary"}],
        "birthday": {"value": {"year": 1990, "month": 1, "day": 2}},
        "customfield": "ZZSECRETVALUE",
    }
    put(2, f"{n['profile']}/Profile.json", json.dumps(profile))
    put(
        2,
        f"{n['account']}/zzuser@example.com.SubscriberInfo.json",
        json.dumps(
            {"email": "zzuser@example.com", "phonenumberfield": "ZZ+216 000", "locale": "fr"}
        ),
    )
    put(2, f"{n['account']}/zzuser@example.com.SubscriberInfo.html", "<html>ZZACCOUNT</html>")
    put(
        2,
        f"{n['account']}/Access Log Activity/Activities.csv",
        "Activity Timestamp,Activity Type,Product Name,User Agent String,IP Address,extracolumn\n"
        + "".join(
            f"{_stamp(START + timedelta(days=i))},login,ZZPRODUCT,ZZAGENT,203.0.113.{i},ZZ\n"
            for i in range(6)
        ),
    )
    truth.at_names = 2

    out_dir.mkdir(parents=True, exist_ok=True)
    for number, members in parts.items():
        if number == drop_part or not members:
            continue
        path = out_dir / f"takeout-20260901T000000Z-{number:03d}.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in sorted(members.items()):
                archive.writestr(name, data)
        truth.zips.append(path)
        truth.members += len(members)
    return truth

"""A fake TikTok-style data export with the same structure as the real one, and fake values.

Writes samples/social/fake_tiktok.json and fake_tiktok.zip (the same JSON in an archive).
Everything personal-looking is a planted marker (see MARKER_PREFIXES) so tests can prove that
none of it reaches the database: links, user names, message / comment / search text, IPs,
devices, carriers, networks, and the whole of the sections the connector must never read.

Planted patterns, 2026-09-07 (Mon) .. 2026-11-30 (Mon), 12 complete ISO weeks, local +01:00
(`plain=True` plants none of the patterns marked *):
- evening sessions every day: a login, then 5-15 views; views and logins follow the same
  hours, so their hour histograms line up (offset 0);
- * late-night sessions (23:00-05:00 local) are rare until 2026-11-09 and common after;
- * one low-volume week (2026-10-12), one 3-hour session (2026-10-20), a re-watch burst in the
  last 4 weeks (28-day look-back), and the daily quiet gap drifting 25 min later every week
  from 2026-10-12; a morning session every day anchors the gap's end;
- logins start 6 weeks before the first view; followers and following span 2 years;
- direct messages: fixed counts of sent and received (see Truth);
- three exact duplicate view records (same time, same link), to exercise the occurrence counter;
- the off-TikTok list appears twice with identical content, under two different parents;
- live comments carry both a time string and the matching epoch (RawTime);
- time strings have no zone (written in UTC) except comments and likes, which say " UTC".
"""

from __future__ import annotations

import json
import random
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

SEED = 7
LOCAL = timezone(timedelta(hours=1))
START = date(2026, 9, 7)
END = date(2026, 11, 30)  # a Monday: the last day is partial, as an export day is
LATE_RECENT_FROM = date(2026, 11, 9)
QUIET_WEEK = date(2026, 10, 12)  # Monday of the one low-volume week
LONG_SESSION_DAY = date(2026, 10, 20)
REWATCH_FROM = date(2026, 11, 2)  # the last 4 complete weeks re-watch much more
DRIFT_FROM = date(2026, 10, 12)  # from here the day's quiet gap moves later every week
DRIFT_MINUTES_PER_WEEK = 25
PRE_LOGIN_DAYS = 42  # logins start this many days before the first view
SELF_NAME = "ZZUSERself"
ENTRY_NAME = "user_data_tiktok.json"
LAYER = "Data Export"  # the real export has one extra top-level layer above its sections

# Substrings that must never appear in the database or in any output.
MARKER_PREFIXES = (
    "ZZLINK",
    "ZZUSER",
    "ZZTEXT",
    "ZZDEVICE",
    "ZZCARRIER",
    "ZZNET",
    "ZZSRC",
    "ZZLIVE",
    "ZZSECRET",
    "192.0.2.",
    "ZZPHOTO",
)
EVENT_NAMES = tuple(
    f"EVENT_{name}"
    for name in (
        "APP_OPEN",
        "APP_CLOSE",
        "SEARCH",
        "VIEW_ITEM",
        "PURCHASE",
        "ADD_TO_CART",
        "LOGIN",
        "SIGN_UP",
        "SHARE",
        "PAGE_VIEW",
        "CHECKOUT",
        "SUBSCRIBE",
        "TUTORIAL",
        "LEVEL_UP",
        "REGISTER",
    )
)
EVENTS = EVENT_NAMES + tuple(f"EVENT_CUSTOM_{i:02d}" for i in range(30))  # 45 distinct
SHARED_CONTENT = ("video", "sound")
SHARE_METHODS = ("copy_link", "sms", "whatsapp")
SOURCES = tuple(f"ZZSRCapp{i}" for i in range(5))


@dataclass
class Truth:
    """What the generator planted, for tests to compare against."""

    counts: dict[str, int] = field(default_factory=dict)
    dm_sent: int = 0
    dm_received: int = 0
    duplicate_views: int = 3
    empty_links: int = 3  # views kept without a link
    empty_sources: int = 4  # off-TikTok records kept without a source
    dm_unknown: int = 0  # messages with an empty sender
    post_likes: list[int] = field(default_factory=list)  # the true numbers behind the text
    late_views_before: int = 0
    late_views_after: int = 0
    logins_before_views: int = 0
    rewatch_views: int = 0
    long_session: tuple[date, int] | None = None  # (day, estimated minutes)


def _utc(local: datetime, string_offset_hours: int = 0) -> str:
    """The time as the export writes it: a no-zone string in the zone `string_offset_hours`."""
    moment = local.astimezone(timezone(timedelta(hours=string_offset_hours)))
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def _at(day: date, hour: float) -> datetime:
    midnight = datetime(day.year, day.month, day.day, tzinfo=LOCAL)
    return midnight + timedelta(hours=hour)


def _days() -> list[date]:
    return [START + timedelta(days=i) for i in range((END - START).days + 1)]


Session = tuple[datetime, int, tuple[int, int]]  # start, number of views, seconds between


def _drift_hours(day: date, plain: bool) -> float:
    if plain or day < DRIFT_FROM:
        return 0.0
    return DRIFT_MINUTES_PER_WEEK * ((day - DRIFT_FROM).days // 7 + 1) / 60


def _sessions(
    rng: random.Random, day: date, plain: bool, late_rise: bool = True
) -> list[Session]:
    shift = _drift_hours(day, plain)
    normal = (30, 120)
    if not plain and QUIET_WEEK <= day < QUIET_WEEK + timedelta(days=7):
        if rng.random() < 0.8:
            return [(_at(day, 20.0 + shift + rng.uniform(0, 1)), rng.randint(3, 6), normal)]
        return []
    out = [(_at(day, 7.5 + rng.uniform(0, 0.6) + shift), rng.randint(4, 8), normal)]
    if rng.random() < 0.5:
        out.append((_at(day, rng.choice((12.5, 13.1)) + shift), rng.randint(5, 12), normal))
    if not plain and day == LONG_SESSION_DAY:
        out.append((_at(day, 19.0), 95, (60, 180)))  # about 3 hours without a 30-minute pause
        return sorted(out)
    out += [
        (_at(day, rng.uniform(17.0, 22.4) + shift), rng.randint(5, 15), normal)
        for _ in range(rng.randint(2, 3))
    ]
    chance = 0.85 if day >= LATE_RECENT_FROM and not plain and late_rise else 0.06
    if rng.random() < chance:  # past midnight belongs to this day
        out.append((_at(day, rng.uniform(23.2, 26.5) + shift), rng.randint(5, 15), normal))
    return sorted(out)


def sections(doc: dict) -> dict:
    """The dict holding the export's sections, with or without the extra top-level layer."""
    return doc[LAYER] if LAYER in doc else doc


def build_export(
    *,
    string_offset_hours: int = 0,
    login_shift_hours: int = 0,
    extra_chat_key: str | None = None,
    extra_layer: bool = True,
    plain: bool = False,
    late_rise: bool = True,
) -> tuple[dict, Truth]:
    """The fake export as a dict, and the planted truth.

    `string_offset_hours`: the zone the no-zone time strings are written in (0 = UTC, as TikTok
    does; 1 would be local time). `login_shift_hours` moves every login, to test the histogram
    comparison. `extra_chat_key` adds a second conversation under that (marker) key.
    `extra_layer` puts every section under one extra top-level key, like the real export
    (False: no such layer). `plain` plants none of the activity patterns (see the module doc).
    `late_rise=False` plants all but the rise in late nights, so the shifting quiet gap is not
    hidden by it.
    """
    rng = random.Random(SEED)
    truth = Truth()
    string = lambda moment: _utc(moment, string_offset_hours)  # noqa: E731
    views, logins = [], []
    n_link = 0
    links_by_day: dict[date, list[str]] = {}

    def login_record(when: datetime) -> dict:
        return {
            "Date": string(when + timedelta(hours=login_shift_hours)),
            "IP": f"192.0.2.{rng.randint(1, 250)}",
            "DeviceModel": f"ZZDEVICEmodel{rng.randint(1, 3)}",
            "DeviceSystem": f"ZZDEVICEos{rng.randint(1, 3)}",
            "NetworkType": "ZZNETwifi",
            "Carrier": "ZZCARRIERone",
        }

    for offset in range(PRE_LOGIN_DAYS, 0, -1):  # logins from before the first view
        day = START - timedelta(days=offset)
        for _ in range(rng.randint(2, 3)):
            logins.append(login_record(_at(day, rng.uniform(17.0, 22.4))))
    truth.logins_before_views = len(logins)

    for day in _days():
        candidates = [
            link
            for back in range(1, 29)
            for link in links_by_day.get(day - timedelta(days=back), ())
        ]
        p_rewatch = 0.35 if (not plain and day >= REWATCH_FROM) else 0.03
        todays: list[str] = []
        for start, n_views, (low, high) in _sessions(rng, day, plain, late_rise):
            logins.append(login_record(start))
            moment = start
            first = None
            for _ in range(n_views):
                moment += timedelta(seconds=rng.randint(low, high))
                first = first or moment
                if candidates and rng.random() < p_rewatch:
                    link = rng.choice(candidates)
                    truth.rewatch_views += 1
                else:
                    n_link += 1
                    link = f"https://v.invalid/ZZLINK{n_link}"
                    todays.append(link)
                views.append({"Date": string(moment), "Link": link})
                if moment.hour >= 23 or moment.hour < 5:
                    if day >= LATE_RECENT_FROM:
                        truth.late_views_after += 1
                    else:
                        truth.late_views_before += 1
            if (low, high) == (60, 180):
                minutes = int((moment - first).total_seconds() // 60) + 1
                truth.long_session = (day, minutes)
        links_by_day[day] = todays
    views[3]["Link"] = ""
    views[4]["Link"] = None
    del views[7]["Link"]
    views.extend(dict(views[10 * i + 5]) for i in range(truth.duplicate_views))

    def sparse(count: int, link: str, key: str = "Date", lk: str = "Link") -> list[dict]:
        out = []
        for i in range(count):
            when = _at(rng.choice(_days()), rng.uniform(8, 23))
            out.append({key: string(when), lk: f"https://v.invalid/ZZLINK{link}{i}"})
        return out

    def stamped(items: list[dict], key: str, suffix: str = "") -> list[dict]:
        return [{**i, key: i[key] + suffix} for i in items]

    likes = stamped(sparse(40, "like", "date", "link"), "date", " UTC")
    favorite_videos = sparse(12, "fav")
    favorite_sounds = sparse(6, "sound")
    reposts = sparse(5, "repost")
    shares = [
        {
            **item,
            "SharedContent": rng.choice(SHARED_CONTENT),
            "Method": rng.choice(SHARE_METHODS),
        }
        for item in sparse(15, "share")
    ]
    searches = [
        {"Date": s["Date"], "SearchTerm": f"ZZTEXT search {i}"}
        for i, s in enumerate(sparse(25, "q"))
    ]
    comments = [
        {
            "date": c["Date"] + " UTC",
            "comment": f"ZZTEXT comment {i}",
            "photo": f"ZZPHOTO{i}",
            "url": f"https://v.invalid/ZZLINKcomment{i}",
        }
        for i, c in enumerate(sparse(18, "c"))
    ]
    posts = []
    for i, post in enumerate(sparse(12, "post")):
        n_likes = rng.randint(0, 300) if i % 3 else rng.randint(1000, 90000)
        truth.post_likes.append(n_likes)
        # the real export writes Likes as text: plain, padded, with thousands separators, or int
        text = (str(n_likes), f" {n_likes} ", f"{n_likes:,}", n_likes)[i % 4]
        posts.append({**post, "Likes": text})

    def long_history(count: int, prefix: str) -> list[dict]:
        out = []
        for i in range(count):
            day = START + timedelta(days=rng.randint(-730, (END - START).days - 8))
            out.append({"Date": string(_at(day, rng.uniform(8, 23))), "UserName": f"{prefix}{i}"})
        return out

    followers = long_history(300, "ZZUSERfan")  # two years of history
    following = long_history(150, "ZZUSERfollowing")
    # 45 event names with skewed but realistic repetition: 1,400 records, so every name repeats
    weights = [1.0 / (i + 3) for i in range(len(EVENTS))]
    off = [
        {
            "TimeStamp": string(_at(rng.choice(_days()), rng.uniform(8, 23))),
            "Source": rng.choice(SOURCES),
            "Event": rng.choices(EVENTS, weights)[0],
        }
        for _ in range(1400)
    ]

    for record in off[: truth.empty_sources]:
        record["Source"] = ""

    chats: dict[str, list[dict]] = {}
    keys = [f"Chat History with ZZUSERchat{i}" for i in range(4)]
    if extra_chat_key:
        keys.append(extra_chat_key)
    for key in keys:
        messages = []
        for i in range(rng.randint(60, 100)):
            sent = rng.random() < 0.55
            unknown = keys.index(key) < 2 and i == 0  # two messages with an empty sender
            truth.dm_unknown += unknown
            if not unknown:
                truth.dm_sent += sent
                truth.dm_received += not sent
            when = _at(rng.choice(_days()), rng.uniform(9, 24))
            messages.append(
                {
                    "Date": string(when),
                    "From": ""
                    if unknown
                    else SELF_NAME.upper()
                    if sent and i % 2
                    else (SELF_NAME if sent else f"ZZUSERchat{keys.index(key)}"),
                    "Content": f"ZZTEXT message {i}",
                }
            )
        chats[key] = messages

    live: dict[str, dict] = {}
    for i in range(6):
        when = _at(rng.choice(_days()), rng.uniform(18, 22))
        live_comments = []
        for j in range(rng.randint(1, 4)):
            at = when + timedelta(minutes=j + 1)
            live_comments.append(
                {
                    "CommentTime": string(at),
                    "RawTime": int(at.timestamp()),
                    "Content": f"ZZTEXT live comment {j}",
                }
            )
        live[f"ZZLIVEroom{i}"] = {"WatchTime": string(when), "Comments": live_comments}

    def newest_first(items: list[dict], key: str) -> list[dict]:
        return sorted(items, key=lambda r: r[key], reverse=True)

    doc = {
        "Profile Info": {
            "ProfileMap": {"userName": SELF_NAME, "bioDescription": "ZZTEXT bio ZZSECRETbio"},
            # a decoy: nothing under Profile Info may ever be picked up as a stream
            "LoginHistoryList": [{"Date": "2000-01-01 00:00:00", "IP": "192.0.2.250"}],
        },
        "Autofill": {"AutofillList": [{"Value": "ZZSECRETautofill"}]},
        "Status List": {"Status": [{"Note": "ZZSECRETstatus"}]},
        "Settings": {
            "Settings": {"VideoList": [{"Date": "2000-01-01 00:00:00", "Link": "ZZLINKsettings"}]}
        },
        "Activity": {
            "Video Browsing History": {"VideoList": newest_first(views, "Date")},
            "Login History": {"LoginHistoryList": newest_first(logins, "Date")},
            "Favorite Videos": {"FavoriteVideoList": newest_first(favorite_videos, "Date")},
            "Favorite Sounds": {"FavoriteSoundList": newest_first(favorite_sounds, "Date")},
            "Like List": {"ItemFavoriteList": newest_first(likes, "date")},
            "Share History": {"ShareHistoryList": newest_first(shares, "Date")},
            "Search": {"SearchList": newest_first(searches, "Date")},
            "Repost": {"RepostList": newest_first(reposts, "Date")},
            "Mirror": {"OffTikTokActivityDataList": newest_first(off, "TimeStamp")},
        },
        "Comment": {"Comments": {"CommentsList": newest_first(comments, "date")}},
        "Direct Messages": {"Direct Messages": {"ChatHistory": chats}},
        "Follower": {"FansList": newest_first(followers, "Date")},
        "Following": {"Following": newest_first(following, "Date")},
        "Posts": {"VideoList": newest_first(posts, "Date")},
        "Off TikTok Activity": {"OffTikTokActivityDataList": newest_first(off, "TimeStamp")},
        "Live": {"WatchLiveMap": live},
    }
    if extra_layer:
        doc = {LAYER: doc}
    truth.counts = {
        "views": len(views),
        "logins": len(logins),
        "likes": len(likes),
        "favorite_videos": len(favorite_videos),
        "favorite_sounds": len(favorite_sounds),
        "reposts": len(reposts),
        "shares": len(shares),
        "searches": len(searches),
        "comments": len(comments),
        "posts": len(posts),
        "followers": len(followers),
        "following": len(following),
        "off_tiktok": len(off),
        "dm": truth.dm_sent + truth.dm_received + truth.dm_unknown,
        "live_watch": len(live),
        "live_comments": sum(len(v["Comments"]) for v in live.values()),
    }
    return doc, truth


def generate(out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    doc, _ = build_export()
    text = json.dumps(doc, ensure_ascii=False, indent=1)
    json_path = out_dir / "fake_tiktok.json"
    zip_path = out_dir / "fake_tiktok.zip"
    json_path.write_bytes((text + "\n").encode("utf-8"))
    fixed = (2026, 1, 1, 0, 0, 0)  # a fixed timestamp keeps the archive reproducible
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(zipfile.ZipInfo(ENTRY_NAME, fixed), text + "\n")
    return json_path, zip_path


if __name__ == "__main__":
    out = Path(__file__).resolve().parents[3] / "samples" / "social"
    for written in generate(out):
        print(f"wrote {written}")

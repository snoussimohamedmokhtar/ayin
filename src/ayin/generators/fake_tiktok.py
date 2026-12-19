"""A fake TikTok-style data export with the same structure as the real one, and fake values.

Writes samples/social/fake_tiktok.json and fake_tiktok.zip (the same JSON in an archive).
Everything personal-looking is a planted marker (see MARKER_PREFIXES) so tests can prove that
none of it reaches the database: links, user names, message / comment / search text, IPs,
devices, carriers, networks, and the whole of the sections the connector must never read.

Planted patterns, 2026-09-07 (Mon) .. 2026-11-29 (Sun), 12 ISO weeks, local time +01:00:
- evening sessions every day: a login, then 5-15 views; views and logins follow the same
  hours, so their hour histograms line up (offset 0);
- late-night sessions (23:00-05:00 local) are rare until 2026-11-09 and common after;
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
END = date(2026, 11, 29)
LATE_RECENT_FROM = date(2026, 11, 9)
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


def _utc(local: datetime, string_offset_hours: int = 0) -> str:
    """The time as the export writes it: a no-zone string in the zone `string_offset_hours`."""
    moment = local.astimezone(timezone(timedelta(hours=string_offset_hours)))
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def _at(day: date, hour: float) -> datetime:
    midnight = datetime(day.year, day.month, day.day, tzinfo=LOCAL)
    return midnight + timedelta(hours=hour)


def _days() -> list[date]:
    return [START + timedelta(days=i) for i in range((END - START).days + 1)]


def _session_starts(rng: random.Random, day: date) -> list[datetime]:
    starts = [_at(day, rng.choice((7.5, 8.2, 12.5, 13.1))) for _ in range(rng.randint(0, 1))]
    starts += [_at(day, rng.uniform(17.0, 22.4)) for _ in range(rng.randint(2, 3))]
    chance = 0.85 if day >= LATE_RECENT_FROM else 0.06
    if rng.random() < chance:
        starts.append(_at(day, rng.uniform(23.2, 26.5)))  # past midnight belongs to this day
    return sorted(starts)


def sections(doc: dict) -> dict:
    """The dict holding the export's sections, with or without the extra top-level layer."""
    return doc[LAYER] if LAYER in doc else doc


def build_export(
    *,
    string_offset_hours: int = 0,
    login_shift_hours: int = 0,
    extra_chat_key: str | None = None,
    extra_layer: bool = True,
) -> tuple[dict, Truth]:
    """The fake export as a dict, and the planted truth.

    `string_offset_hours`: the zone the no-zone time strings are written in (0 = UTC, as TikTok
    does; 1 would be local time). `login_shift_hours` moves every login, to test the histogram
    comparison. `extra_chat_key` adds a second conversation under that (marker) key.
    `extra_layer` puts
    every section under one extra top-level key, like the real export (False: no such layer).
    """
    rng = random.Random(SEED)
    truth = Truth()
    string = lambda moment: _utc(moment, string_offset_hours)  # noqa: E731
    views, logins = [], []
    n_link = 0
    for day in _days():
        for start in _session_starts(rng, day):
            shifted = start + timedelta(hours=login_shift_hours)
            logins.append(
                {
                    "Date": string(shifted),
                    "IP": f"192.0.2.{rng.randint(1, 250)}",
                    "DeviceModel": f"ZZDEVICEmodel{rng.randint(1, 3)}",
                    "DeviceSystem": f"ZZDEVICEos{rng.randint(1, 3)}",
                    "NetworkType": "ZZNETwifi",
                    "Carrier": "ZZCARRIERone",
                }
            )
            moment = start
            for _ in range(rng.randint(5, 15)):
                moment += timedelta(seconds=rng.randint(30, 120))
                n_link += 1
                views.append({"Date": string(moment), "Link": f"https://v.invalid/ZZLINK{n_link}"})
                if moment.hour >= 23 or moment.hour < 5:
                    if day >= LATE_RECENT_FROM:
                        truth.late_views_after += 1
                    else:
                        truth.late_views_before += 1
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
    followers = [
        {"Date": f["Date"], "UserName": f"ZZUSERfan{i}"} for i, f in enumerate(sparse(30, "f"))
    ]
    following = [
        {"Date": f["Date"], "UserName": f"ZZUSERfollowing{i}"}
        for i, f in enumerate(sparse(20, "g"))
    ]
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
        for i in range(rng.randint(12, 25)):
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

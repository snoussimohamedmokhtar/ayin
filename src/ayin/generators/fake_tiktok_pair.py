"""Two fake TikTok exports of the same person's two accounts. Invented data only.

The accounts overlap in time (they are active on many of the same days) and chat with each
other: each export holds the same conversation, seen from its own side, so a message sent by
the first account appears in the first export as sent and in the second as received. Each also
has one chat with an outsider. Names start with "ZZUSER" so tests can look for them.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

START = date(2026, 9, 1)
DAYS = 40
NAME_A = "ZZUSERalpha"
NAME_B = "ZZUSERbeta"
OUTSIDERS = {NAME_A: "ZZUSERoutsiderone", NAME_B: "ZZUSERoutsidertwo"}


@dataclass
class PairTruth:
    views: dict[str, int] = field(default_factory=dict)  # by account name
    logins: dict[str, int] = field(default_factory=dict)
    between: int = 0  # messages exchanged between the two accounts (counted once)
    outside: dict[str, int] = field(default_factory=dict)  # messages with an outsider
    shared_days: int = 0  # days on which both accounts viewed something


def _string(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def _chat(messages: list[dict], me: str, other: str) -> list[dict]:
    return [
        {"Date": m["Date"], "From": m["From"], "Content": f"ZZTEXT {me} {other} {i}"}
        for i, m in enumerate(messages)
    ]


def build_pair(*, days: int = DAYS, seed: int = 11) -> tuple[dict, dict, PairTruth]:
    """(export of the first account, export of the second, what was planted)."""
    rng = random.Random(seed)
    truth = PairTruth()
    docs: dict[str, dict] = {}
    day_sets: dict[str, set[date]] = {}
    for name in (NAME_A, NAME_B):
        views, logins = [], []
        seen_days: set[date] = set()
        for n in range(days):
            day = START + timedelta(days=n)
            if rng.random() < 0.8:  # active on most days: the accounts' days overlap a lot
                seen_days.add(day)
                for k in range(rng.randint(3, 8)):
                    at = datetime(
                        day.year, day.month, day.day, rng.randint(7, 23), rng.randint(0, 59), k
                    )
                    views.append(
                        {
                            "Date": _string(at),
                            "Link": f"https://example.invalid/ZZLINK{name}{n}x{k}",
                        }
                    )
                at = datetime(
                    day.year, day.month, day.day, rng.randint(7, 12), rng.randint(0, 59), 0
                )
                logins.append({"Date": _string(at), "IP": "192.0.2.1"})
        day_sets[name] = seen_days
        truth.views[name] = len(views)
        truth.logins[name] = len(logins)
        docs[name] = {"views": views, "logins": logins}
    truth.shared_days = len(day_sets[NAME_A] & day_sets[NAME_B])

    between = []
    for i in range(30):  # one shared conversation
        day = START + timedelta(days=rng.randint(0, days - 1))
        at = datetime(day.year, day.month, day.day, rng.randint(8, 23), rng.randint(0, 59), i % 60)
        between.append({"Date": _string(at), "From": rng.choice((NAME_A, NAME_B))})
    truth.between = len(between)

    exports = {}
    for name, other in ((NAME_A, NAME_B), (NAME_B, NAME_A)):
        outsider = OUTSIDERS[name]
        outside = []
        for i in range(25):
            day = START + timedelta(days=rng.randint(0, days - 1))
            at = datetime(
                day.year, day.month, day.day, rng.randint(8, 23), rng.randint(0, 59), i % 60
            )
            outside.append({"Date": _string(at), "From": rng.choice((name, outsider))})
        truth.outside[name] = len(outside)
        chats = {
            f"Chat History with {other}": _chat(between, name, other),
            f"Chat History with {outsider}": _chat(outside, name, outsider),
        }
        exports[name] = {
            "Data Export": {
                "Profile Info": {"ProfileMap": {"userName": name}},
                "Activity": {
                    "Video Browsing History": {"VideoList": docs[name]["views"]},
                    "Login History": {"LoginHistoryList": docs[name]["logins"]},
                    "Favorite Videos": {"FavoriteVideoList": []},
                    "Favorite Sounds": {"FavoriteSoundList": []},
                    "Like List": {"ItemFavoriteList": []},
                    "Share History": {"ShareHistoryList": []},
                    "Search": {"SearchList": []},
                    "Repost": {"RepostList": []},
                },
                "Direct Messages": {"Direct Messages": {"ChatHistory": chats}},
                # the importer wants every section to exist; these are empty
                "Comment": {"Comments": {"CommentsList": []}},
                "Follower": {"FansList": []},
                "Following": {"Following": []},
                "Posts": {"VideoList": []},
                "Off TikTok Activity": {"OffTikTokActivityDataList": []},
                "Live": {"WatchLiveMap": {}},
            }
        }
    return exports[NAME_A], exports[NAME_B], truth


def generate(out_dir: Path, **options) -> tuple[Path, Path, PairTruth]:
    out_dir.mkdir(parents=True, exist_ok=True)
    first, second, truth = build_pair(**options)
    paths = []
    for label, doc in (("a", first), ("b", second)):
        path = out_dir / f"fake_tiktok_{label}.json"
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        paths.append(path)
    return paths[0], paths[1], truth

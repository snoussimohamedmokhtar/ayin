import itertools
from datetime import UTC, date, datetime, timedelta, timezone

from ayin.analysis.data import UNCATEGORIZED, Txn
from ayin.analysis.system.data import SysEvent

_ids = itertools.count(1)


def account_id(conn, platform: str = "test") -> int:
    """The id of a test account (created on first use) for hand-written event inserts."""
    conn.execute(
        "INSERT OR IGNORE INTO accounts (platform, label) VALUES (?, ?)",
        (platform, f"{platform}-main"),
    )
    return conn.execute(
        "SELECT id FROM accounts WHERE label = ?", (f"{platform}-main",)
    ).fetchone()[0]


def assert_money_is_int(numbers) -> None:
    """Every value under a key ending in '_minor' (at any depth) must be an int."""
    if isinstance(numbers, dict):
        for key, value in numbers.items():
            if key.endswith("_minor"):
                values = value.values() if isinstance(value, dict) else [value]
                assert all(type(v) is int for v in values), (key, value)
            else:
                assert_money_is_int(value)
    elif isinstance(numbers, list):
        for item in numbers:
            assert_money_is_int(item)


def txn(
    day: date | str,
    amount_minor: int,
    *,
    currency: str = "TND",
    entity: str | None = None,
    category: str = UNCATEGORIZED,
    text: str | None = None,
) -> Txn:
    n = next(_ids)
    return Txn(
        event_id=n,
        source="test",
        dedup_key=f"k{n}",
        day=date.fromisoformat(day) if isinstance(day, str) else day,
        amount_minor=amount_minor,
        currency=currency,
        text=text or entity or "x",
        entity=entity,
        category=category,
    )


def sysev(
    local: str, event_type: str, *, app: str | None = None, offset_hours: int = 1
) -> SysEvent:
    """A winlog event at local time 'YYYY-MM-DD HH:MM[:SS]' (default offset +01:00)."""
    n = next(_ids)
    moment = datetime.fromisoformat(local.replace(" ", "T"))
    aware = moment.replace(tzinfo=timezone(timedelta(hours=offset_hours)))
    return SysEvent(
        event_id=n,
        source="winlog",
        dedup_key=f"System:{n}:{aware.astimezone(UTC).isoformat()}",
        local=moment,
        utc=aware.astimezone(UTC),
        type=event_type,
        provider="test",
        app=app,
    )


def day_session(day: str, start: str = "08:00", end: str = "18:00", end_type="shutdown"):
    """A boot at `start` and `end_type` at `end` on `day`; `end` < `start` means after midnight."""
    first = date.fromisoformat(day)
    last = first + timedelta(days=1) if end < start else first
    return [sysev(f"{day} {start}", "boot"), sysev(f"{last.isoformat()} {end}", end_type)]


def socev(
    stream: str,
    local: datetime | str,
    tag: object = None,
    *,
    content: str | None = None,
    conversation: str | None = None,
    direction: str | None = None,
    event_type: str | None = None,
    account: str = "",
    platform: str = "",
    own_dm: bool = False,
):
    """A social event at a local (+01:00) wall-clock time; `tag` only makes the key unique."""
    from ayin.analysis.social.data import SocialEvent

    n = next(_ids)
    moment = datetime.fromisoformat(local.replace(" ", "T")) if isinstance(local, str) else local
    aware = moment.replace(tzinfo=timezone(timedelta(hours=1)))
    return SocialEvent(
        event_id=n,
        dedup_key=f"tiktok|{stream}|{n}|{tag}",
        stream=stream,
        type=event_type or stream,
        local=moment,
        utc=aware.astimezone(UTC),
        content=content,
        conversation=conversation,
        direction=direction,
        account=account,
        platform=platform,
        own_dm=own_dm,
    )


def socdays(stream: str, first_day: date, counts: list[int], *, hour: int = 20, step_s: int = 30):
    """`counts[i]` events on day first_day + i, starting at `hour`, `step_s` seconds apart."""
    out = []
    for i, n in enumerate(counts):
        start = datetime(first_day.year, first_day.month, first_day.day, hour) + timedelta(days=i)
        out += [socev(stream, start + timedelta(seconds=k * step_s), f"{i}-{k}") for k in range(n)]
    return out

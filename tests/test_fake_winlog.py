import json
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

from ayin.connectors.winlog_json import import_winlog
from ayin.generators import fake_winlog as fake

COMMITTED = Path(__file__).resolve().parents[1] / "samples" / "winlog"


def _events(conn, event_type=None):
    sql = "SELECT * FROM events WHERE source = 'winlog'"
    params = ()
    if event_type:
        sql += " AND type = ?"
        params = (event_type,)
    return conn.execute(sql + " ORDER BY ts_utc, id", params).fetchall()


def _local(row) -> datetime:
    return datetime.fromisoformat(row["ts"])


def test_committed_samples_match_the_generator(tmp_path):
    for generated in fake.generate(tmp_path):
        committed = COMMITTED / generated.name
        # Compare lines, not bytes: git may rewrite line endings on checkout.
        assert committed.read_text(encoding="utf-8").splitlines() == (
            generated.read_text(encoding="utf-8").splitlines()
        ), f"{committed.name} is stale: run python -m ayin.generators.fake_winlog"


def test_samples_use_only_the_default_allow_listed_fields():
    for path in COMMITTED.glob("*.jsonl"):
        header, *records = path.read_text(encoding="utf-8").splitlines()
        assert json.loads(header)["fields"] == list(fake.FIELDS)
        assert "message" not in path.read_text(encoding="utf-8")


def test_both_files_import_with_overlap_deduplicated_and_three_bad_lines(db_conn, tmp_path):
    part1, part2 = fake.generate(tmp_path)

    first = import_winlog(db_conn, part1)
    second = import_winlog(db_conn, part2)

    assert first.errors == [] and first.duplicates == 0
    assert second.duplicates > 0  # the overlapping week
    assert [e.message.split(":")[0] for e in second.errors] == [
        "not valid JSON", "field 'user'", "field 'record_id'",
    ]
    keys = [row["dedup_key"] for row in _events(db_conn)]
    assert len(keys) == len(set(keys))
    assert import_winlog(db_conn, part2).inserted == 0  # re-import is a no-op


def test_planted_no_use_week(winlog_db):
    start, end = fake.NO_USE_WEEK
    days = {_local(row).date() for row in _events(winlog_db)}

    assert not any(start <= day <= end for day in days)
    assert start - timedelta(days=1) in days and end + timedelta(days=1) in days


def test_planted_unexpected_shutdowns_in_one_week(winlog_db):
    found = [_local(row) for row in _events(winlog_db, "unexpected_shutdown")]

    assert len(found) == 2
    assert {d.isocalendar()[:2] for d in found} == {(2026, 42)}  # same ISO week
    assert len(_events(winlog_db, "boot")) > len(_events(winlog_db, "shutdown"))


def test_planted_repeated_crashes(winlog_db):
    apps = Counter(
        json.loads(row["metadata"])["app"] for row in _events(winlog_db)
        if row["type"] in ("app_crash", "app_hang")
    )

    assert apps == {fake.CRASH_APP: 7, "musicbox.exe": 1, "mailclient.exe": 1}


def test_planted_late_nights_rise_in_the_last_three_weeks(winlog_db):
    late_nights: Counter = Counter()
    for row in _events(winlog_db, "shutdown"):
        moment = _local(row)
        if moment.hour >= 23 or moment.hour < 5:
            started = (moment - timedelta(hours=5)).date()
            late_nights[started - timedelta(days=started.weekday())] += 1

    recent = [n for monday, n in late_nights.items() if monday >= fake.LATE_RECENT_FROM]
    earlier = [n for monday, n in late_nights.items() if monday < fake.LATE_RECENT_FROM]
    assert len(recent) == 3 and all(4 <= n <= 6 for n in recent)
    assert all(n <= 1 for n in earlier)


def test_first_switch_on_stays_stable(winlog_db):
    first_boot: dict[date, datetime] = {}
    for row in _events(winlog_db, "boot"):
        moment = _local(row)
        first_boot.setdefault(moment.date(), moment)
    weekday_minutes = [m.hour * 60 + m.minute for m in first_boot.values() if m.weekday() < 5]

    assert 7 * 60 + 45 <= min(weekday_minutes) and max(weekday_minutes) <= 8 * 60 + 30


def test_mapping_types_and_other(winlog_db):
    types = Counter(row["type"] for row in _events(winlog_db))

    assert types["other"] > 0 and types["update_installed"] == 3 and types["update_failed"] == 1
    assert set(types) == {
        "boot", "shutdown", "unexpected_shutdown", "sleep", "wake", "app_crash", "app_hang",
        "update_installed", "update_failed", "other",
    }

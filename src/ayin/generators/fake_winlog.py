"""Fake Windows event-log exports (~3 months) with planted patterns.

Writes the same JSON Lines format as scripts/export_winlog.ps1 (default
fields, no messages) into samples/winlog/: two files overlapping by a week.

Planted patterns, 2026-09-07 (Mon) .. 2026-11-29 (Sun), 12 ISO weeks:
- late-night sessions (past 23:00) rise in the last 3 weeks: 0-1 nights a week
  before, 4-6 after;
- photoeditor.exe crashes 7 times over 12 days;
- two unexpected shutdowns in the same week;
- one week with no use at all;
- first switch-on time stays stable (no rhythm drift).
Plus ordinary noise ('other' events), monthly updates, two one-off crashes of
other apps and three malformed lines in part 2.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

SEED = 2026
TZ = timezone(timedelta(hours=1))  # Africa/Tunis: no DST
START = date(2026, 9, 7)
END = date(2026, 11, 29)
NO_USE_WEEK = (date(2026, 9, 28), date(2026, 10, 4))
SKIPPED_DAYS = (date(2026, 9, 20), date(2026, 10, 11), date(2026, 11, 1))  # quiet Sundays
LATE_RECENT_FROM = date(2026, 11, 9)  # the last 3 weeks
UNEXPECTED_SHUTDOWNS = (
    datetime(2026, 10, 13, 16, 40, tzinfo=TZ),
    datetime(2026, 10, 15, 11, 20, tzinfo=TZ),
)
REBOOT_AFTER = timedelta(minutes=25)
CRASH_APP = "photoeditor.exe"
CRASHES = (
    datetime(2026, 10, 19, 14, 10, tzinfo=TZ),
    datetime(2026, 10, 19, 16, 45, tzinfo=TZ),
    datetime(2026, 10, 21, 15, 20, tzinfo=TZ),
    datetime(2026, 10, 22, 10, 5, tzinfo=TZ),
    datetime(2026, 10, 26, 14, 40, tzinfo=TZ),
    datetime(2026, 10, 28, 11, 15, tzinfo=TZ),
    datetime(2026, 10, 30, 15, 55, tzinfo=TZ),
)
ONE_OFF_CRASHES = (
    (datetime(2026, 9, 16, 15, 0, tzinfo=TZ), "Application Error", 1000, "musicbox.exe"),
    (datetime(2026, 11, 4, 10, 30, tzinfo=TZ), "Application Hang", 1002, "mailclient.exe"),
)
UPDATE_DAYS = {date(2026, 9, 8): 19, date(2026, 10, 13): 20, date(2026, 10, 14): 19,
               date(2026, 11, 10): 19}
PART1_END = date(2026, 10, 25)
PART2_START = date(2026, 10, 19)  # one week of overlap
FIELDS = ("time", "log", "record_id", "provider", "event_id", "level", "app")

KERNEL_GENERAL = "Microsoft-Windows-Kernel-General"
KERNEL_POWER = "Microsoft-Windows-Kernel-Power"
TROUBLESHOOTER = "Microsoft-Windows-Power-Troubleshooter"
EVENTLOG = "EventLog"
SCM = "Service Control Manager"
UPDATE = "Microsoft-Windows-WindowsUpdateClient"
SPP = "Microsoft-Windows-Security-SPP"
INFO, WARNING, ERROR, CRITICAL = 4, 3, 2, 1


@dataclass(frozen=True)
class Entry:
    time: datetime
    log: str
    provider: str
    event_id: int
    level: int
    app: str | None = None


def _at(day: date, minutes: int) -> datetime:
    """`minutes` after local midnight of `day` (may run past midnight)."""
    return datetime.combine(day, time(0), tzinfo=TZ) + timedelta(minutes=minutes)


def _days() -> list[date]:
    days, day = [], START
    while day <= END:
        if not (NO_USE_WEEK[0] <= day <= NO_USE_WEEK[1]) and day not in SKIPPED_DAYS:
            days.append(day)
        day += timedelta(days=1)
    return days


def _late_days(rng: random.Random, days: list[date]) -> set[date]:
    by_week: dict[date, list[date]] = {}
    for day in days:
        if day != END:  # keep the last night inside the export range
            by_week.setdefault(day - timedelta(days=day.weekday()), []).append(day)
    late: set[date] = set()
    for monday, week_days in sorted(by_week.items()):
        count = rng.randint(4, 6) if monday >= LATE_RECENT_FROM else rng.randint(0, 1)
        late.update(rng.sample(week_days, min(count, len(week_days))))
    return late


def _entries() -> list[Entry]:
    rng = random.Random(SEED)
    days = _days()
    late = _late_days(rng, days)
    unexpected = {moment.date(): moment for moment in UNEXPECTED_SHUTDOWNS}
    entries: list[Entry] = []

    def system(moment: datetime, provider: str, event_id: int, level: int = INFO) -> None:
        entries.append(Entry(moment, "System", provider, event_id, level))

    def boot(moment: datetime) -> None:
        system(moment, KERNEL_GENERAL, 12)
        system(moment + timedelta(seconds=4), EVENTLOG, 6005)

    for day in days:
        weekday = day.weekday() < 5
        start = _at(day, (465 if weekday else 570) + rng.randint(0, 45 if weekday else 60))
        if day in late:
            recent = day >= LATE_RECENT_FROM
            end = _at(day, 24 * 60 + (rng.randint(30, 120) if recent else rng.randint(-40, 40)))
        else:
            end = _at(day, 18 * 60 + 30 + rng.randint(0, 240))

        boot(start)
        if day in UPDATE_DAYS:
            event_id = UPDATE_DAYS[day]
            level = INFO if event_id == 19 else ERROR
            system(start + timedelta(minutes=12), UPDATE, event_id, level)
        entries.append(Entry(start + timedelta(minutes=1), "Application", SPP, 16384, INFO))

        lunch = None
        if weekday:
            sleep_at = _at(day, 12 * 60 + 25 + rng.randint(0, 10))
            wake_at = sleep_at + timedelta(minutes=50 + rng.randint(0, 10))
            system(sleep_at, KERNEL_POWER, 42)
            system(wake_at, TROUBLESHOOTER, 1)
            lunch = (sleep_at, wake_at)

        # Background noise while the computer is on.
        for _ in range(rng.randint(3, 6)):
            span = int((end - start).total_seconds())
            moment = start + timedelta(seconds=rng.randint(60, span - 60))
            if lunch and lunch[0] <= moment <= lunch[1]:
                continue
            system(moment, SCM, 7036)

        crash_at = unexpected.get(day)
        if crash_at:
            # Power lost: nothing more is logged until the next boot, which
            # reports the unexpected shutdown (Kernel-Power 41 + EventLog 6008).
            entries[:] = [e for e in entries if not (crash_at < e.time <= crash_at + REBOOT_AFTER)]
            system(crash_at - timedelta(minutes=2), SCM, 7036)
            reboot = crash_at + REBOOT_AFTER
            boot(reboot)
            system(reboot + timedelta(seconds=6), KERNEL_POWER, 41, CRITICAL)
            system(reboot + timedelta(seconds=8), EVENTLOG, 6008, ERROR)

        system(end - timedelta(seconds=2), EVENTLOG, 6006)
        system(end, KERNEL_GENERAL, 13)

    for moment in CRASHES:
        entries.append(Entry(moment, "Application", "Application Error", 1000, ERROR, CRASH_APP))
        entries.append(
            Entry(moment + timedelta(seconds=30), "Application", "Windows Error Reporting", 1001,
                  INFO)
        )
    for moment, provider, event_id, app in ONE_OFF_CRASHES:
        entries.append(Entry(moment, "Application", provider, event_id, ERROR, app))
    return entries


def _with_record_ids(entries: list[Entry]) -> list[dict]:
    """Records as the script writes them: per log, in record-id (= time) order."""
    first_id = {"System": 50_001, "Application": 20_001}
    records = []
    for log in ("System", "Application"):
        in_log = sorted((e for e in entries if e.log == log), key=lambda e: (e.time, e.provider))
        for offset, entry in enumerate(in_log):
            records.append(
                {
                    "time": entry.time.strftime("%Y-%m-%dT%H:%M:%S") + "+01:00",
                    "log": log,
                    "record_id": first_id[log] + offset,
                    "provider": entry.provider,
                    "event_id": entry.event_id,
                    "level": entry.level,
                    "app": entry.app,
                }
            )
    return records


def _header(first: date, last: date) -> dict:
    return {
        "format": "ayin-winlog",
        "version": 1,
        "start": f"{first.isoformat()}T00:00:00+01:00",
        "end": f"{(last + timedelta(days=1)).isoformat()}T06:00:00+01:00",
        "fields": list(FIELDS),
    }


MALFORMED = (
    '{"time": "2026-11-12T09:00:00+01:00", "log": "System", "record_id": ',  # cut off
    json.dumps({"time": "2026-11-12T09:05:00+01:00", "log": "System", "record_id": 1,
                "provider": SCM, "event_id": 7036, "level": 4, "app": None,
                "user": "someone"}),  # field outside the allow-list
    json.dumps({"time": "2026-11-12T09:10:00+01:00", "log": "System",
                "provider": SCM, "event_id": 7036, "level": 4, "app": None}),  # no record_id
)


def _write(path: Path, first: date, last: date, records: list[dict], malformed: bool) -> None:
    def in_range(record: dict) -> bool:
        # A late session belongs to the day it started; its shutdown may fall after midnight.
        day = date.fromisoformat(record["time"][:10])
        return first <= day <= last + timedelta(days=1) if last == END else first <= day <= last

    lines = [json.dumps(_header(first, last))]
    lines += [json.dumps(r) for r in records if in_range(r)]
    if malformed:
        middle = len(lines) // 2
        lines[middle:middle] = list(MALFORMED)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def generate(out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    records = _with_record_ids(_entries())
    part1 = out_dir / "fake_winlog_part1.jsonl"
    part2 = out_dir / "fake_winlog_part2.jsonl"
    _write(part1, START, PART1_END, records, malformed=False)
    _write(part2, PART2_START, END, records, malformed=True)
    return part1, part2


if __name__ == "__main__":
    out = Path(__file__).resolve().parents[3] / "samples" / "winlog"
    for path in generate(out):
        print(f"wrote {path}")

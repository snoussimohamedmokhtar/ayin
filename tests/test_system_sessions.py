import random
from dataclasses import replace
from datetime import date

from factories import day_session, sysev

from ayin.analysis.findings import fingerprint
from ayin.analysis.system.data import load_system_events
from ayin.analysis.system.sessions import (
    build_sessions,
    minutes_per_day,
    system_usage,
    usage_gaps,
)
from ayin.analysis.system.weeks import complete_weeks
from ayin.generators import fake_winlog as fake

AS_OF = date(2026, 11, 29)


def test_boot_to_shutdown_and_lunch_sleep():
    events = [
        sysev("2026-11-02 08:00", "boot"),
        sysev("2026-11-02 09:00", "other"),
        sysev("2026-11-02 12:30", "sleep"),
        sysev("2026-11-02 12:31", "other"),  # logged while going to sleep: ignored
        sysev("2026-11-02 13:30", "wake"),
        sysev("2026-11-02 18:00", "shutdown"),
    ]

    sessions = build_sessions(events, as_of=AS_OF)

    assert [(s.minutes, s.end_kind, s.estimated) for s in sessions] == [
        (270, "sleep", False),
        (270, "shutdown", False),
    ]
    assert minutes_per_day(sessions) == {date(2026, 11, 2): 540}


def test_sessions_are_split_at_local_midnight():
    sessions = build_sessions(day_session("2026-11-02", "20:00", "01:30"), as_of=AS_OF)

    assert minutes_per_day(sessions) == {date(2026, 11, 2): 240, date(2026, 11, 3): 90}


def test_unexpected_shutdown_ends_the_session_at_the_last_event_seen():
    events = [
        sysev("2026-11-02 08:00", "boot"),
        sysev("2026-11-02 10:00", "other"),
        sysev("2026-11-02 10:30", "boot"),
        sysev("2026-11-02 10:30:06", "unexpected_shutdown"),
        sysev("2026-11-02 18:00", "shutdown"),
    ]

    first, second = build_sessions(events, as_of=AS_OF)

    assert (first.end_kind, first.minutes, first.estimated, first.end_event) == (
        "unexpected", 120, True, None
    )
    assert (second.end_kind, second.minutes) == ("shutdown", 450)


def test_a_missing_end_marker_is_estimated_as_missing():
    events = [
        sysev("2026-11-02 08:00", "boot"),
        sysev("2026-11-02 11:00", "other"),
        sysev("2026-11-03 08:00", "boot"),  # no shutdown, no unexpected-shutdown event
        sysev("2026-11-03 17:00", "shutdown"),
    ]

    first, _ = build_sessions(events, as_of=AS_OF)

    assert (first.end_kind, first.minutes) == ("missing", 180)


def test_a_session_still_running_at_as_of_is_open():
    events = [sysev("2026-11-02 08:00", "boot"), sysev("2026-11-02 09:15", "other"),
              sysev("2026-11-03 01:00", "shutdown")]

    (session,) = build_sessions(events, as_of=date(2026, 11, 2))

    assert (session.end_kind, session.minutes) == ("open", 75)


def test_events_before_the_first_start_are_ignored():
    events = [sysev("2026-11-02 07:00", "other"), sysev("2026-11-02 07:30", "shutdown"),
              *day_session("2026-11-02", "08:00", "09:00")]

    assert [s.minutes for s in build_sessions(events, as_of=AS_OF)] == [60]


def test_offsets_use_utc_for_durations():
    # 23:30 at +02:00 to 00:30 at +01:00 is two hours, not one.
    events = [sysev("2026-10-24 23:30", "boot", offset_hours=2),
              sysev("2026-10-25 00:30", "shutdown", offset_hours=1)]

    (session,) = build_sessions(events, as_of=AS_OF)

    assert session.minutes == 120


def test_order_of_input_does_not_matter():
    events = [*day_session("2026-11-02"), *day_session("2026-11-03", "09:00", "02:00")]
    shuffled = events[:]
    random.Random(1).shuffle(shuffled)

    assert build_sessions(shuffled, as_of=AS_OF) == build_sessions(events, as_of=AS_OF)


def test_complete_weeks():
    weeks = complete_weeks(date(2026, 9, 9), date(2026, 10, 3))  # Wed .. Sat

    assert weeks == [date(2026, 9, 14), date(2026, 9, 21)]


# --- findings on the fake data ------------------------------------------------------


def test_monthly_usage_on_the_fake_data(winlog_db):
    events = load_system_events(winlog_db)

    findings = {f.numbers["month"]: f for f in system_usage(events, as_of=AS_OF)}

    assert list(findings) == ["2026-09", "2026-10", "2026-11"]
    october = findings["2026-10"].numbers
    assert october["days_with_use"] == 31 - 4 - 1  # Oct 1-4 in the empty week, Oct 11 skipped
    assert october["estimated_sessions"] == 2  # the two unexpected shutdowns
    assert 0 < october["median_minutes_per_day_used"] < 24 * 60
    assert october["on_minutes"] == sum(october["minutes_by_week"].values())
    assert findings["2026-09"].numbers["partial"] is True  # data starts on the 7th
    assert findings["2026-10"].numbers["partial"] is False
    assert findings["2026-11"].numbers["partial"] is True  # as of the 29th
    assert "computer on 26 of 31 days" in findings["2026-10"].summary
    assert all(type(f.numbers["on_minutes"]) is int for f in findings.values())


def test_the_planted_no_use_week_is_the_only_gap(winlog_db):
    (gap,) = usage_gaps(load_system_events(winlog_db), as_of=AS_OF)

    assert gap.numbers == {
        "first_day": fake.NO_USE_WEEK[0].isoformat(),
        "last_day": fake.NO_USE_WEEK[1].isoformat(),
        "days": 7,
        "ongoing": False,
    }
    assert gap.fingerprint == fingerprint("usage_gap", {"first_day": "2026-09-28"})


def test_an_ongoing_gap_is_reported_and_keeps_its_identity():
    events = day_session("2026-11-02")

    (early,) = usage_gaps(events, as_of=date(2026, 11, 9))
    (later,) = usage_gaps(events, as_of=date(2026, 11, 20))

    assert early.numbers["ongoing"] and early.numbers["days"] == 7
    assert later.numbers["days"] == 18
    assert early.fingerprint == later.fingerprint


def test_short_gaps_are_not_reported():
    events = [*day_session("2026-11-02"), *day_session("2026-11-06")]

    assert usage_gaps(events, as_of=date(2026, 11, 6)) == []
    assert len(usage_gaps(events, as_of=date(2026, 11, 6), min_gap_days=3)) == 1


def test_findings_survive_a_rebuild(winlog_db):
    events = load_system_events(winlog_db)
    rebuilt = [replace(e, event_id=e.event_id + 9_000) for e in reversed(events)]

    def prints(evs):
        findings = system_usage(evs, as_of=AS_OF) + usage_gaps(evs, as_of=AS_OF)
        return [f.fingerprint for f in findings]

    assert prints(rebuilt) == prints(events)
    assert [f.numbers for f in system_usage(rebuilt, as_of=AS_OF)] == [
        f.numbers for f in system_usage(events, as_of=AS_OF)
    ]


def test_no_events_means_no_findings():
    assert system_usage([], as_of=AS_OF) == []
    assert usage_gaps([], as_of=AS_OF) == []

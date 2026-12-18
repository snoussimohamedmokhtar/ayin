from dataclasses import replace
from datetime import date, time, timedelta

from factories import day_session

from ayin.analysis.system.data import load_system_events
from ayin.analysis.system.rhythm import first_on_minutes, rhythm_drift

AS_OF = date(2026, 11, 29)


def _weeks(starts, first_monday=date(2026, 9, 7), days_per_week=5):
    """One week per entry of `starts` ('HH:MM' first switch-on on each weekday)."""
    events = []
    for i, start in enumerate(starts):
        for d in range(days_per_week):
            day = (first_monday + timedelta(weeks=i, days=d)).isoformat()
            events += day_session(day, start, "23:00")
    return events


def test_no_drift_on_the_fake_data(winlog_db):
    assert rhythm_drift(load_system_events(winlog_db), as_of=AS_OF) == []


def test_later_start_is_reported_with_the_shift():
    events = _weeks(["08:00"] * 8 + ["09:30"] * 3)

    (finding,) = rhythm_drift(events, as_of=date(2026, 11, 22))

    n = finding.numbers
    assert (n["direction"], n["shift_minutes"]) == ("later", 90)
    assert (n["recent_median_minutes"], n["baseline_median_minutes"]) == (570, 480)
    assert "1h30 later than before: around 09:30" in finding.summary
    assert "against 08:00" in finding.summary


def test_earlier_start():
    (finding,) = rhythm_drift(_weeks(["09:00"] * 8 + ["07:45"] * 3), as_of=date(2026, 11, 22))

    assert finding.numbers["direction"] == "earlier"
    assert finding.numbers["shift_minutes"] == -75


def test_small_shift_is_not_reported_but_the_threshold_is_a_parameter():
    events = _weeks(["08:00"] * 8 + ["08:40"] * 3)

    assert rhythm_drift(events, as_of=date(2026, 11, 22)) == []
    assert len(rhythm_drift(events, as_of=date(2026, 11, 22), min_shift_minutes=30)) == 1


def test_after_midnight_counts_for_the_evening_before():
    events = [
        *day_session("2026-11-02", "20:00", "21:00"),
        *day_session("2026-11-03", "01:00", "02:00"),
    ]

    first = first_on_minutes(events, as_of=AS_OF, day_boundary=time(5))

    assert first == {date(2026, 11, 2): 20 * 60}  # 01:00 belongs to the 2nd, after 20:00


def test_weeks_with_too_few_days_are_ignored():
    sparse = _weeks(["06:00"] * 3, first_monday=date(2026, 11, 2), days_per_week=2)
    events = _weeks(["08:00"] * 8) + sparse

    found = rhythm_drift(events, as_of=date(2026, 11, 22))

    assert found == []  # the sparse late weeks don't count; the 8 steady ones do


def test_too_few_weeks_gives_insufficient_data():
    (finding,) = rhythm_drift(_weeks(["08:00"] * 4), as_of=date(2026, 10, 4))

    assert finding.type == "insufficient_data"
    assert finding.numbers["have"] == {"weeks_with_enough_days": 4}
    assert finding.numbers["need"] == {"weeks_with_enough_days": 6}


def test_survives_a_rebuild():
    events = _weeks(["08:00"] * 8 + ["10:00"] * 3)
    rebuilt = [replace(e, event_id=e.event_id + 1_000) for e in reversed(events)]

    assert rhythm_drift(rebuilt, as_of=date(2026, 11, 22))[0].fingerprint == (
        rhythm_drift(events, as_of=date(2026, 11, 22))[0].fingerprint
    )


def test_no_events():
    assert rhythm_drift([], as_of=AS_OF) == []

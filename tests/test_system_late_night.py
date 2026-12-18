from datetime import date, time, timedelta

from factories import day_session

from ayin.analysis.system.data import load_system_events
from ayin.analysis.system.late_night import late_night, night_minutes
from ayin.analysis.system.sessions import build_sessions

AS_OF = date(2026, 11, 29)


def _weeks(n_weeks, late_per_week, first_monday=date(2026, 9, 7)):
    """n_weeks of weekday use; the first `late_per_week[i]` days of week i run to 00:30."""
    events = []
    for i in range(n_weeks):
        monday = first_monday + timedelta(weeks=i)
        for d in range(5):
            day = (monday + timedelta(days=d)).isoformat()
            late = d < late_per_week[i]
            events += day_session(day, "08:00", "00:30" if late else "18:00")
    return events


def test_night_minutes_wraps_midnight_and_belongs_to_the_evening():
    sessions = build_sessions(day_session("2026-11-02", "22:00", "01:30"), as_of=AS_OF)

    assert night_minutes(sessions, time(23), time(5)) == {date(2026, 11, 2): 150}


def test_early_morning_session_counts_for_the_previous_evening():
    sessions = build_sessions(day_session("2026-11-03", "04:00", "07:00"), as_of=AS_OF)

    assert night_minutes(sessions, time(23), time(5)) == {date(2026, 11, 2): 60}


def test_planted_rise_in_the_last_three_weeks_is_detected(winlog_db):
    (finding,) = late_night(load_system_events(winlog_db), as_of=AS_OF)

    n = finding.numbers
    assert n["trend"] == "up"
    assert n["recent_weeks"] == ["2026-W46", "2026-W47", "2026-W48"]
    assert len(n["baseline_weeks"]) == 8 and "2026-W40" not in n["baseline_weeks"]  # empty week
    assert n["recent_median_nights"] >= 4 and n["baseline_median_nights"] <= 1
    assert all(4 <= n["nights_by_week"][w] <= 6 for w in n["recent_weeks"])
    assert "are up" in finding.summary and "23:00-05:00" in finding.summary
    assert finding.evidence


def test_steady_pattern_is_flat():
    (finding,) = late_night(_weeks(11, [1, 0] * 6), as_of=date(2026, 11, 22))

    assert finding.numbers["trend"] == "flat"


def test_drop_is_down():
    (finding,) = late_night(_weeks(11, [4] * 8 + [0] * 3), as_of=date(2026, 11, 22))

    assert finding.numbers["trend"] == "down"


def test_short_late_overlap_is_ignored():
    events = []
    for i in range(11):
        monday = date(2026, 9, 7) + timedelta(weeks=i)
        for d in range(5):
            day = (monday + timedelta(days=d)).isoformat()
            end = "23:10" if i >= 8 else "18:00"  # 10 minutes past 23:00 only
            events += day_session(day, "08:00", end)

    (finding,) = late_night(events, as_of=date(2026, 11, 22))

    assert finding.numbers["trend"] == "flat"
    assert late_night(events, as_of=date(2026, 11, 22), min_late_minutes=5)[0].numbers[
        "trend"
    ] == "up"


def test_window_and_thresholds_are_parameters():
    events = _weeks(11, [0] * 8 + [3] * 3)

    assert late_night(events, as_of=date(2026, 11, 22))[0].numbers["trend"] == "up"
    strict = late_night(events, as_of=date(2026, 11, 22), min_increase_nights=4)
    assert strict[0].numbers["trend"] == "flat"
    early = late_night(events, as_of=date(2026, 11, 22), night_start=time(1), night_end=time(6))
    assert early[0].numbers["window"] == "01:00-06:00"
    assert early[0].numbers["trend"] == "flat"  # sessions end at 00:30


def test_too_few_weeks_gives_insufficient_data_with_counts():
    (finding,) = late_night(_weeks(5, [3] * 5), as_of=date(2026, 10, 11))

    assert finding.type == "insufficient_data"
    assert finding.numbers == {
        "analysis": "late_night",
        "have": {"complete_weeks_with_use": 5},
        "need": {"complete_weeks_with_use": 7},
    }
    assert "Not enough data for the late-night trend" in finding.summary
    assert "up" not in finding.summary


def test_empty_weeks_do_not_count_as_weeks_without_late_nights():
    # 3 weeks of use, 3 weeks with none, 3 weeks of use: 9 calendar weeks, 6 with data.
    events = _weeks(3, [0] * 3) + _weeks(3, [5] * 3, first_monday=date(2026, 10, 19))

    (finding,) = late_night(events, as_of=date(2026, 11, 8))

    assert finding.type == "insufficient_data"
    assert finding.numbers["have"] == {"complete_weeks_with_use": 6}


def test_no_events():
    assert late_night([], as_of=AS_OF) == []

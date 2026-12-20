from datetime import date, datetime, timedelta

import pytest
from factories import socev

from ayin.analysis.social.sessions import build_sessions, sessions

MONDAY = date(2026, 9, 7)
AS_OF = date(2026, 12, 31)


def session_at(day: date, hour: int, minutes: int, *, step_s=60):
    """Views `step_s` apart from hour:00, covering `minutes` estimated minutes."""
    start = datetime.combine(day, datetime.min.time()) + timedelta(hours=hour)
    count = (minutes - 1) * 60 // step_s + 1
    return [socev("views", start + timedelta(seconds=step_s * k)) for k in range(count)]


def build(per_week, *, minutes=10, long_weeks=None, long_minutes=130, n_weeks=12):
    """`per_week(i)` sessions of `minutes` each week; `long_weeks` maps week -> long sessions."""
    events = []
    for i in range(n_weeks):
        monday = MONDAY + timedelta(weeks=i)
        for k in range(per_week(i) if callable(per_week) else per_week):
            events += session_at(monday + timedelta(days=k % 7), 8 + 2 * (k // 7), minutes)
        for k in range((long_weeks or {}).get(i, 0)):
            events += session_at(monday + timedelta(days=k % 7), 18, long_minutes)
    end = datetime.combine(MONDAY + timedelta(weeks=n_weeks), datetime.min.time())
    events.append(socev("views", end + timedelta(hours=12)))
    return events


def run(events, **kw):
    return sessions(events, as_of=AS_OF, **kw)


def by_type(findings):
    return {f.type: f for f in findings}


def test_sessions_split_on_gap_and_minutes_are_last_minus_first_plus_one():
    events = session_at(MONDAY, 9, 7) + session_at(MONDAY, 9, 1)[:0]
    later = [
        socev(
            "views", datetime.combine(MONDAY, datetime.min.time()) + timedelta(hours=9, minutes=17)
        )
    ]
    found = build_sessions(sorted(events + later, key=lambda e: e.utc), 10)

    assert [s.minutes for s in found] == [7, 1]
    assert [s.minutes for s in build_sessions(sorted(events + later, key=lambda e: e.utc), 11)] == [
        18
    ]
    assert build_sessions([], 10) == []


def test_a_gap_of_exactly_the_limit_stays_in_the_session():
    a = socev("views", datetime(2026, 9, 7, 9, 0))
    b = socev("views", datetime(2026, 9, 7, 9, 10))
    c = socev("views", datetime(2026, 9, 7, 9, 20, 1))

    assert [len(s.events) for s in build_sessions([a, b, c], 10)] == [2, 1]


def test_steady_sessions_are_steady_and_robust():
    found = by_type(run(build(7)))

    s = found["social_sessions"]
    assert s.numbers["trend"] == "steady" and s.numbers["robust"] is True
    assert s.numbers["recent_sessions_per_week"] == 7.0
    assert found["social_long_session"].numbers["trend"] == "too_few"


@pytest.mark.parametrize(
    ("recent", "trend"), [(8, "steady"), (9, "up"), (6, "steady"), (5, "down")]
)
def test_session_count_threshold_is_twenty_percent(recent, trend):
    s = by_type(run(build(lambda i: 7 if i < 8 else recent)))["social_sessions"]

    assert s.numbers["trend"] == trend and s.numbers["robust"] is True


def test_not_robust_when_the_two_gaps_disagree():
    # views 7 min apart: one session per day at gap 10, but each view is alone at gap 5
    events = []
    for i in range(12):
        monday = MONDAY + timedelta(weeks=i)
        for d in range(7):
            events += session_at(
                monday + timedelta(days=d), 9, 7 * 3 + 1, step_s=420 if i >= 8 else 60
            )
    events.append(socev("views", datetime(2026, 12, 1, 12, 0)))
    s = by_type(run(events))["social_sessions"]

    assert s.numbers["trend"] == "steady"
    assert s.numbers["check_trend"] == "up" and s.numbers["robust"] is False
    assert "not robust" in s.summary


def test_wording_never_claims_time_watched():
    for f in run(build(7)):
        text = (f.summary + " ".join(f.assumptions)).lower().replace("not time watched", "")
        assert "watched" not in text


def test_long_sessions_per_week_and_the_three_longest():
    weeks = {8: 1, 9: 2, 10: 1, 11: 2}  # 6 long sessions in the last 4 weeks
    found = by_type(run(build(5, long_weeks=weeks)))["social_long_session"]
    n = found.numbers

    assert n["trend"] == "up" and n["baseline_long_sessions"] == 0
    assert n["recent_long_sessions"] == 6 and n["recent_long_sessions_per_week"] == 1.5
    assert len(n["longest_recent_sessions"]) == 3
    assert all(x["estimated_minutes"] == 130 for x in n["longest_recent_sessions"])
    assert n["long_session_minutes"] == 120 and n["gap_minutes"] == 10
    assert "130 min" in found.summary


def test_the_three_longest_are_ordered_and_dated():
    events = build(5)
    for day, minutes in (
        (MONDAY + timedelta(weeks=9), 200),
        (MONDAY + timedelta(weeks=10, days=2), 300),
        (MONDAY + timedelta(weeks=11, days=3), 250),
        (MONDAY + timedelta(weeks=11, days=4), 150),
    ):
        events += session_at(day, 21, minutes)
    events.sort(key=lambda e: e.utc)
    n = by_type(run(events))["social_long_session"].numbers

    assert [(x["date"], x["estimated_minutes"]) for x in n["longest_recent_sessions"]] == [
        ((MONDAY + timedelta(weeks=10, days=2)).isoformat(), 300),
        ((MONDAY + timedelta(weeks=11, days=3)).isoformat(), 250),
        ((MONDAY + timedelta(weeks=9)).isoformat(), 200),
    ]


def test_long_threshold_is_a_parameter_and_inclusive():
    events = build(5, long_weeks={9: 1}, long_minutes=120)

    assert by_type(run(events))["social_long_session"].numbers["recent_long_sessions"] == 1
    assert (
        by_type(run(events, long_minutes=121))["social_long_session"].numbers[
            "recent_long_sessions"
        ]
        == 0
    )


def test_a_long_session_before_the_recent_weeks_is_baseline():
    found = by_type(run(build(5, long_weeks={2: 2})))["social_long_session"]

    assert found.numbers["baseline_long_sessions"] == 2 and found.numbers["trend"] == "too_few"
    assert found.numbers["recent_long_sessions"] == 0


def test_too_few_weeks_gives_insufficient_data_for_both():
    found = run(build(5, n_weeks=6))

    assert [f.type for f in found] == ["insufficient_data", "insufficient_data"]
    assert {f.numbers["analysis"] for f in found} == {
        "social_sessions_views",
        "social_long_session_views",
    }
    assert found[0].numbers["have"]["complete_weeks"] == 6
    assert found[0].numbers["need"] == {"complete_weeks": 8}


def test_other_streams_and_empty_input():
    events = build(5)
    noise = [socev("logins", datetime(2026, 10, 1, 9, k)) for k in range(30)]

    assert run([]) == []
    assert [f.numbers for f in run(events)] == [f.numbers for f in run(events + noise)]


def test_deterministic():
    events = build(5, long_weeks={9: 1})

    assert run(events) == run(events)


def test_the_fake_export_finds_its_planted_long_session(social_events):
    found = by_type(sessions(social_events, as_of=AS_OF))
    from ayin.generators.fake_tiktok import build_export

    _, truth = build_export()

    assert found["social_long_session"].numbers["baseline_long_sessions"] >= 1
    assert truth.long_session is not None
    assert found["social_sessions"].numbers["gap_minutes"] == 10


def test_long_session_trend_needs_five_in_total_across_both_periods():
    four = by_type(run(build(5, long_weeks={2: 2, 9: 2})))["social_long_session"]
    five = by_type(run(build(5, long_weeks={2: 2, 9: 3})))["social_long_session"]

    assert four.numbers["trend"] == "too_few"
    assert (four.numbers["recent_long_sessions"], four.numbers["baseline_long_sessions"]) == (2, 2)
    assert five.numbers["trend"] != "too_few" and five.numbers["trend"] == "up"


def test_too_few_long_sessions_say_so_with_both_counts_and_still_list_the_longest():
    found = by_type(run(build(5, long_weeks={2: 1, 9: 1})))["social_long_session"]

    assert "Too few long sessions to call a trend: 1 of 120 estimated minutes or more" in (
        found.summary
    )
    assert "1 in the 8 weeks before" in found.summary
    assert "Longest in the last weeks:" in found.summary and "130 min" in found.summary
    assert len(found.numbers["longest_recent_sessions"]) == 3
    assert "is up" not in found.summary and "is down" not in found.summary


def test_the_minimum_long_sessions_is_a_parameter():
    events = build(5, long_weeks={2: 1, 9: 1})

    assert by_type(run(events, min_long_sessions=2))["social_long_session"].numbers["trend"] == "up"

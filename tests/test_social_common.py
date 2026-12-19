from datetime import date, datetime, timedelta

import pytest
from factories import socev

from ayin.analysis.pipeline import analyze, coverage
from ayin.analysis.social.common import split_weeks, stream_window, window_text
from ayin.analysis.social.data import load_social_events
from ayin.analysis.timeline import sample_evidence, trend_points, trend_ratio, week_key


def test_loader_reads_times_streams_and_hashes_only(social_db):
    events = load_social_events(social_db)

    assert {e.stream for e in events} >= {"views", "logins", "dm", "followers"}
    view = next(e for e in events if e.stream == "views" and e.content)
    assert len(view.content) == 32 and view.source == "social"
    assert view.coverage_name == "social:views"
    assert view.local.tzinfo is None and view.utc.tzinfo is not None
    assert (view.utc - view.local.replace(tzinfo=view.utc.tzinfo)).total_seconds() == -3600
    assert [e.utc for e in events] == sorted(e.utc for e in events)


def test_stream_windows_are_per_stream(social_db):
    events = load_social_events(social_db)
    views = stream_window(events, "views", date(2030, 1, 1))
    followers = stream_window(events, "followers", date(2030, 1, 1))

    assert views.first_day == date(2026, 9, 7) and views.last_day <= date(2026, 12, 2)
    assert followers.last_day != views.last_day  # each stream has its own span
    assert len(views.weeks) == 12  # the final, partial days belong to no complete week
    assert followers.first_day < views.first_day  # the follower history is far longer
    assert stream_window(events, "nothing", date(2030, 1, 1)) is None
    assert stream_window(events, "views", date(2020, 1, 1)) is None


def week_of_events(monday: date, stream: str = "views", per_day: int = 1) -> list:
    return [
        socev(stream, datetime.combine(monday + timedelta(days=d), datetime.min.time()), n)
        for d in range(7)
        for n in range(per_day)
    ]


def test_only_complete_weeks_count_and_the_last_day_may_be_partial():
    monday = date(2026, 9, 7)
    events = week_of_events(monday) + week_of_events(monday + timedelta(days=7))
    # data ends on the second Sunday: that day may be partial, so only week 1 is complete
    window = stream_window(events, "views", date(2026, 12, 31))
    assert window.last_day == date(2026, 9, 20) and window.weeks == [monday]
    # data goes on past that Sunday: now week 2 is complete too
    events += [socev("views", datetime(2026, 9, 21, 10, 0), 99)]
    assert len(stream_window(events, "views", date(2026, 12, 31)).weeks) == 2
    # an explicit earlier as_of inside the data is a complete day, since the data goes on
    assert len(stream_window(events, "views", date(2026, 9, 20)).weeks) == 2


def test_a_week_that_starts_before_the_data_is_not_complete():
    events = week_of_events(date(2026, 9, 8))  # starts on a Tuesday
    events.append(socev("views", datetime(2026, 9, 28, 9, 0), 9))

    weeks = stream_window(events, "views", date(2026, 12, 31)).weeks
    assert date(2026, 9, 7) not in weeks and weeks[0] == date(2026, 9, 14)


def test_split_weeks_and_window_text():
    weeks = [date(2026, 9, 7) + timedelta(days=7 * i) for i in range(12)]

    recent, baseline = split_weeks(weeks, recent=3, baseline=8, min_baseline=4)
    assert recent == weeks[-3:] and baseline == weeks[-11:-3]
    assert split_weeks(weeks[:6], recent=3, baseline=8, min_baseline=4) is None
    assert window_text(weeks) == f"{week_key(weeks[0])}..{week_key(weeks[-1])}"


@pytest.mark.parametrize(
    ("recent", "baseline", "expected"),
    [(120, 100, "up"), (80, 100, "down"), (110, 100, "steady"), (5, 0, "up"), (0, 0, "steady")],
)
def test_trend_ratio(recent, baseline, expected):
    assert trend_ratio(recent, baseline, 0.2) == expected


def test_trend_points():
    assert trend_points(15, 9, 5) == "up" and trend_points(4, 9, 5) == "down"
    assert trend_points(12, 9, 5) == "steady"


def test_sample_evidence_is_bounded_even_spread_and_deterministic():
    events = [
        socev("views", datetime(2026, 9, 7, 8, 0) + timedelta(minutes=i), i) for i in range(1000)
    ]

    chosen = sample_evidence(events, 50)

    assert len(chosen) == 50 and chosen == sample_evidence(events, 50)
    ids = [e.event_id for e in events]
    assert chosen[0] == ids[0] and chosen == sorted(chosen) and chosen[-1] > ids[900]
    assert sample_evidence(events[:3], 50) == ids[:3]


def test_coverage_lists_each_social_stream_with_its_own_dates(social_db):
    events = load_social_events(social_db)

    sources = {s.name: s for s in coverage([], [], events, as_of=date(2030, 1, 1))}

    assert sources["social:views"].data_start == date(2026, 9, 7)
    assert sources["social:followers"].data_start < sources["social:views"].data_start
    assert all(s.as_of == s.data_end for s in sources.values())


def test_analyze_accepts_social_events(social_db):
    events = load_social_events(social_db)

    assert analyze([], as_of=date(2026, 11, 29), social_events=events) is not None

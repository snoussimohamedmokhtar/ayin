from datetime import date, datetime, timedelta

import pytest
from factories import socev

from ayin.analysis.checkin.features import (
    DM_LATE_SENT,
    LATE_NIGHT_SHARE,
    QUIET_GAP_START,
    SESSION_MINUTES,
    VIEWS_LOGGED,
    daily_features,
    day_of,
)

D0 = date(2026, 10, 5)  # a Monday; frame() data starts at 12:00 that day
B = D0 + timedelta(days=1)  # the first complete day of frame()


def at(day, hour, minute=0, second=0):
    return datetime.combine(day, datetime.min.time()).replace(
        hour=hour, minute=minute, second=second
    )


def views(day, count, *, hour=12, step_s=30):
    start = at(day, hour)
    return [socev("views", start + timedelta(seconds=step_s * k)) for k in range(count)]


def frame(days=6, count=40):
    """Views every day from D0, plus a closing day so the earlier ones are complete."""
    out = []
    for i in range(days):
        out += views(D0 + timedelta(days=i), count)
    return out


def test_a_day_runs_from_five_to_five():
    assert day_of(at(D0, 4, 59)) == D0 - timedelta(days=1)
    assert day_of(at(D0, 5, 0)) == D0
    assert day_of(at(D0, 23, 59)) == D0


def test_first_and_last_days_are_left_out_as_partial():
    feats = daily_features(frame(6))

    assert sorted(feats) == [D0 + timedelta(days=i) for i in range(1, 5)]
    assert VIEWS_LOGGED in feats[B]


def test_views_after_midnight_belong_to_the_day_they_started():
    events = frame(6) + views(D0 + timedelta(days=2), 3, hour=1)  # 01:00 on D0+2
    feats = daily_features(events)

    assert feats[D0 + timedelta(days=1)][VIEWS_LOGGED] == 43.0
    assert feats[D0 + timedelta(days=2)][VIEWS_LOGGED] == 40.0


def test_late_night_share_counts_23_to_05_and_needs_enough_views():
    events = frame(6)
    day = D0 + timedelta(days=1)
    events += views(day, 10, hour=23, step_s=60) + views(day + timedelta(days=1), 10, hour=2)
    feats = daily_features(events)

    assert feats[day][LATE_NIGHT_SHARE] == pytest.approx(100 * 20 / 60)
    thin = daily_features(frame(6, count=10))
    assert LATE_NIGHT_SHARE not in thin[B] and thin[B][VIEWS_LOGGED] == 10.0


def test_session_minutes_sum_the_estimated_minutes_of_sessions_starting_that_day():
    day = D0 + timedelta(days=1)
    events = frame(6)  # 40 views 30 s apart -> one 20-minute session a day (19.5 -> 20)
    feats = daily_features(events)
    assert feats[day][SESSION_MINUTES] == 20.0

    extra = views(day, 5, hour=18, step_s=120)  # 9 more estimated minutes
    assert daily_features(events + extra)[day][SESSION_MINUTES] == 29.0


def test_the_quiet_gap_start_is_minutes_after_midnight():
    events = frame(6)
    feats = daily_features(events)

    assert QUIET_GAP_START in feats[B]
    assert 12 * 60 <= feats[B][QUIET_GAP_START] < 36 * 60


def test_a_day_without_any_social_event_is_missing_not_zero():
    events = [e for e in frame(8) if e.day != D0 + timedelta(days=3)]
    feats = daily_features(events)

    assert D0 + timedelta(days=3) not in feats
    assert D0 + timedelta(days=2) in feats and D0 + timedelta(days=4) in feats


def test_dm_late_sent_counts_only_sent_late_messages_inside_dm_coverage():
    events = frame(8)
    day = D0 + timedelta(days=2)
    events += [
        socev("dm", at(D0, 9), direction="sent", conversation="c"),
        socev("dm", at(day, 23, 30), direction="sent", conversation="c"),
        socev("dm", at(day, 23, 40), direction="sent", conversation="c"),
        socev("dm", at(day, 23, 50), direction="received", conversation="c"),
        socev("dm", at(day, 12), direction="sent", conversation="c"),
        socev("dm", at(D0 + timedelta(days=5), 10), direction="sent", conversation="c"),
    ]
    feats = daily_features(events)

    assert feats[day][DM_LATE_SENT] == 2.0
    assert feats[D0 + timedelta(days=1)][DM_LATE_SENT] == 0.0
    assert DM_LATE_SENT not in feats.get(D0, {})  # the dm stream's first day is partial
    assert DM_LATE_SENT not in feats.get(D0 + timedelta(days=5), {})  # and so is its last


def test_no_dm_stream_means_no_dm_feature():
    assert all(DM_LATE_SENT not in f for f in daily_features(frame(8)).values())


def test_empty_input_and_other_streams_only():
    assert daily_features([]) == {}
    assert (
        daily_features([socev("logins", at(D0, 9)), socev("logins", at(D0 + timedelta(days=4), 9))])
        == {}
    )

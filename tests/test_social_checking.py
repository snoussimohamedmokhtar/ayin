from datetime import date, datetime, timedelta

import pytest
from factories import socev

from ayin.analysis.social.checking import checking_frequency

MONDAY = date(2026, 9, 7)
AS_OF = date(2026, 12, 31)


def at(day: date, hour: int, minute: int = 0, second: int = 0):
    return datetime.combine(day, datetime.min.time()) + timedelta(
        hours=hour, minutes=minute, seconds=second
    )


def logins(per_week, n_weeks=12, first=MONDAY):
    out = []
    for i in range(n_weeks):
        monday = first + timedelta(weeks=i)
        for k in range(per_week(i) if callable(per_week) else per_week):
            out.append(socev("logins", at(monday + timedelta(days=k % 7), 7 + k // 7, 3 * k % 60)))
    out.append(socev("logins", at(first + timedelta(weeks=n_weeks), 12)))
    return out


def views_after_logins(login_events, *, after_s=60, skip=0):
    """One view per login `after_s` seconds later (a 1-view session), skipping `skip` of them."""
    return [
        socev("views", e.local + timedelta(seconds=after_s))
        for i, e in enumerate(login_events)
        if i >= skip and e.local.hour < 12
    ]


def run(events, **kw):
    return checking_frequency(events, as_of=AS_OF, **kw)


def test_steady_logins():
    (f,) = run(logins(7))

    assert f.type == "social_checking_frequency" and f.numbers["trend"] == "steady"
    assert f.numbers["recent_median_logins_per_week"] == 7
    assert "Login events (likely app opens) per week is steady" in f.summary


@pytest.mark.parametrize(
    ("recent", "trend"), [(8, "steady"), (9, "up"), (6, "steady"), (5, "down")]
)
def test_trend_threshold(recent, trend):
    (f,) = run(logins(lambda i: 7 if i < 8 else recent))

    assert f.numbers["trend"] == trend


def test_diagnostic_without_views_says_not_assessed():
    (f,) = run(logins(7))

    d = f.numbers["login_diagnostic"]
    assert d["status"] == "insufficient" and d["sessions"] == 0
    assert "link not assessed" in f.summary


def test_views_right_after_logins_are_above_chance():
    lg = logins(7)
    views = views_after_logins(lg)
    (f,) = run(lg + views)
    d = f.numbers["login_diagnostic"]

    assert d["status"] == "ok" and d["share_percent"] == 100.0
    assert d["chance_percent"] < 20 and d["link"] == "above chance"
    assert d["points_above_chance"] == pytest.approx(100 - d["chance_percent"], abs=0.1)
    assert "above chance" in f.summary


def test_views_unrelated_to_logins_are_not_above_chance():
    lg = logins(7)
    views = []
    for i in range(12):
        for d in range(7):
            views.append(socev("views", at(MONDAY + timedelta(weeks=i, days=d), 21, 13)))
            views.append(socev("views", at(MONDAY + timedelta(weeks=i, days=d), 15, 41)))
    (f,) = run(lg + views)
    d = f.numbers["login_diagnostic"]

    assert d["status"] == "ok" and d["share_percent"] == 0.0 and d["link"] == "not above chance"


def test_chance_level_shifts_session_starts_three_hours_both_ways():
    # logins at 08:00 daily; a session starting at 11:00 is 3 h after one: chance sees it, real not
    lg = [socev("logins", at(MONDAY + timedelta(days=d), 8)) for d in range(84)]
    lg.append(socev("logins", at(MONDAY + timedelta(days=84), 12)))
    views = [socev("views", at(MONDAY + timedelta(days=d), 11, 0, 30)) for d in range(84)]
    (f,) = run(lg + views)
    d = f.numbers["login_diagnostic"]

    assert d["share_percent"] == 0.0
    assert d["chance_shifted_earlier_percent"] == 100.0 and d["chance_shifted_later_percent"] == 0.0
    assert d["chance_percent"] == 50.0


def test_the_window_is_five_minutes_inclusive():
    lg = logins(7)
    inside = run(lg + views_after_logins(lg, after_s=300))[0].numbers["login_diagnostic"]
    outside = run(lg + views_after_logins(lg, after_s=301))[0].numbers["login_diagnostic"]

    assert inside["share_percent"] == 100.0 and outside["share_percent"] == 0.0


def test_fewer_than_thirty_sessions_is_not_assessed_with_counts():
    lg = logins(1)
    (f,) = run(lg + views_after_logins(lg))

    d = f.numbers["login_diagnostic"]
    assert d["status"] == "insufficient" and 0 < d["sessions"] < 30
    assert f"{d['sessions']} view sessions in the shared window, 30 needed" in f.summary


def test_only_weeks_in_both_streams_are_used():
    lg = logins(7, first=MONDAY + timedelta(weeks=4), n_weeks=8)
    views = views_after_logins(logins(7))  # views cover 12 weeks, logins only the last 8
    (f,) = run(lg + views)

    d = f.numbers["login_diagnostic"]
    # the views end on a Sunday, so that last week is treated as possibly partial
    assert d["shared_weeks"] == 7 and d["status"] == "ok"
    assert d["window"] == "2026-W41..2026-W47"


def test_too_few_weeks_gives_insufficient_data_with_counts():
    (f,) = run(logins(7, n_weeks=6))

    assert f.type == "insufficient_data"
    assert f.numbers["analysis"] == "social_checking_frequency_logins"
    assert f.numbers["have"]["complete_weeks"] == 6 and f.numbers["need"] == {"complete_weeks": 8}


def test_no_logins_no_findings_and_deterministic():
    assert run([]) == []
    lg = logins(7)
    events = lg + views_after_logins(lg)

    assert run(events) == run(events)


def test_the_fake_export_gets_a_finding(social_events):
    (f,) = checking_frequency(social_events, as_of=AS_OF)

    assert f.type == "social_checking_frequency"
    assert f.numbers["login_diagnostic"]["status"] == "ok"
    assert f.numbers["login_diagnostic"]["shared_weeks"] >= 8

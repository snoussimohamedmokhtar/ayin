from datetime import date, datetime, timedelta

import pytest
from factories import socev

from ayin.analysis.social.rewatch import rewatch

FIRST = date(2026, 8, 3)  # a Monday; weeks from W32
AS_OF = date(2026, 12, 31)


def build(weeks: int, share_by_week, *, per_week: int = 140, linkless_per_week: int = 0):
    """Each week: `per_week` linked views; the first `share*per_week` repeat a video from
    the week before (always inside 28 days), the rest are new. share_by_week(i) is 0..1."""
    events = []
    counter = 0
    previous: list[str] = []
    for i in range(weeks):
        monday = FIRST + timedelta(weeks=i)
        repeats = round(share_by_week(i) * per_week) if previous else 0
        current = []
        for k in range(per_week):
            day = monday + timedelta(days=k % 7, hours=0)
            when = datetime.combine(day, datetime.min.time()) + timedelta(hours=10, minutes=k)
            if k < repeats:
                content = previous[k % len(previous)]
            else:
                counter += 1
                content = f"v{counter}"
            current.append(content)
            events.append(socev("views", when, content=content))
        for k in range(linkless_per_week):
            when = datetime.combine(monday + timedelta(days=k % 7), datetime.min.time())
            events.append(socev("views", when.replace(hour=22, minute=k % 60), content=None))
        previous = [c for c in current[repeats:]] or previous
    events.append(
        socev(
            "views",
            datetime.combine(FIRST + timedelta(weeks=weeks), datetime.min.time()),
            content="end",
        )
    )
    return events


def run(events, **kw):
    return rewatch(events, as_of=AS_OF, **kw)


def test_a_steady_share_is_steady():
    (finding,) = run(build(16, lambda i: 0.05))

    assert finding.type == "social_rewatch" and finding.numbers["trend"] == "steady"
    assert finding.numbers["recent_median_share_percent"] == pytest.approx(5.0, abs=0.1)


@pytest.mark.parametrize(("late", "trend"), [(0.08, "steady"), (0.10, "up"), (0.35, "up")])
def test_rise_threshold_is_five_points(late, trend):
    (finding,) = run(build(16, lambda i: 0.05 if i < 11 else late))

    assert finding.numbers["trend"] == trend


def test_a_fall_is_reported():
    (finding,) = run(build(16, lambda i: 0.30 if i < 11 else 0.05))

    assert finding.numbers["trend"] == "down"


def test_numbers_and_wording():
    (finding,) = run(build(16, lambda i: 0.05 if i < 11 else 0.35, linkless_per_week=3))
    n = finding.numbers

    assert n["lookback_days"] == 28 and n["recent_median_share_percent"] == 35.0
    assert n["views_without_link"] == 48
    assert "repeat a video already viewed in the previous 28 days is up" in finding.summary
    assert "48 views without a link could not be matched" in finding.summary
    assert "watched" not in finding.summary.lower()


def test_a_video_seen_29_days_earlier_does_not_count():
    old = socev("views", datetime(2026, 8, 3, 10, 0), content="same")
    far = socev("views", datetime(2026, 8, 3, 10, 0) + timedelta(days=29), content="same")
    near = socev("views", datetime(2026, 8, 3, 10, 0) + timedelta(days=28), content="same")
    base = build(16, lambda i: 0.0)
    (without,) = run(base)
    (with_far,) = run([*base, old, far])
    (with_near,) = run([*base, old, near])

    assert with_far.numbers["share_percent_by_week"] == without.numbers["share_percent_by_week"]
    assert with_near.numbers["share_percent_by_week"] != without.numbers["share_percent_by_week"]


def test_early_weeks_without_a_full_lookback_are_left_out():
    (finding,) = run(build(16, lambda i: 0.05))

    assert finding.numbers["weeks_left_out"] >= 4  # the first 4 weeks lack 28 days behind them
    assert "2026-W32" not in finding.numbers["share_percent_by_week"]


def test_too_short_a_stream_gives_insufficient_data_with_counts():
    (finding,) = run(build(8, lambda i: 0.05))

    assert finding.type == "insufficient_data"
    assert finding.numbers["analysis"] == "social_rewatch_views"
    assert finding.numbers["have"]["complete_weeks"] == 8
    assert finding.numbers["need"] == {"complete_weeks_with_full_lookback_and_enough_views": 8}


def test_thin_weeks_are_not_used():
    (finding,) = run(build(16, lambda i: 0.05, per_week=60))

    assert finding.type == "insufficient_data"


def test_views_without_links_are_excluded_from_the_share():
    plain = run(build(16, lambda i: 0.05))[0]
    padded = run(build(16, lambda i: 0.05, linkless_per_week=40))[0]

    assert padded.numbers["share_percent_by_week"] == plain.numbers["share_percent_by_week"]
    assert padded.numbers["views_without_link"] == 16 * 40


def test_other_streams_are_ignored():
    events = build(16, lambda i: 0.05)
    noise = [socev("likes", datetime(2026, 10, 1, 9, k), content="x") for k in range(5)]

    assert run(events)[0].numbers == run(events + noise)[0].numbers


def test_no_views_no_findings():
    assert run([]) == []


def test_the_planted_rewatch_burst_is_found(social_events):
    # only 12 weeks long; its planted low-volume week has just 20 linked views
    (finding,) = rewatch(social_events, as_of=AS_OF, min_views_per_week=10)

    assert finding.numbers["trend"] == "up"
    assert finding.numbers["recent_median_share_percent"] > 15
    assert finding.numbers["views_without_link"] > 0


def test_the_fake_exports_low_volume_week_is_left_out_at_the_default_minimum(social_events):
    (finding,) = rewatch(social_events, as_of=AS_OF)

    assert finding.type == "insufficient_data"
    assert finding.numbers["have"]["complete_weeks_with_full_lookback_and_enough_views"] == 7


def test_the_plain_export_is_steady(plain_social_events):
    (finding,) = rewatch(plain_social_events, as_of=AS_OF, min_views_per_week=10)

    assert finding.numbers["trend"] == "steady"

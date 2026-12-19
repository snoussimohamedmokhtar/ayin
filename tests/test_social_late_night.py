from datetime import date, datetime, timedelta

import pytest
from factories import socdays, socev

from ayin.analysis.social.late_night import late_night

MONDAY = date(2026, 9, 7)
AS_OF = date(2026, 12, 31)


def week_counts(total: int, late: int, early: int):
    """Daily counts for a week: `total` views a day, `late` of them at 23:30, `early` at 02:00."""
    return [(total - late - early, late, early)] * 7


def build(weeks: list[tuple[int, int, int]], *, extra_day: bool = True):
    events = []
    for i, (normal, late, early) in enumerate(weeks):
        first = MONDAY + timedelta(days=7 * i)
        events += socdays("views", first, [normal] * 7, hour=20)
        events += socdays("views", first, [late] * 7, hour=23, step_s=20)
        events += socdays("views", first, [early] * 7, hour=2, step_s=20)
    if extra_day:
        events.append(
            socev(
                "views",
                datetime.combine(
                    MONDAY + timedelta(days=7 * len(weeks)), datetime.min.time()
                ).replace(hour=12),
                "end",
            )
        )
    return events


def run(events, **kw):
    return late_night(events, as_of=AS_OF, **kw)


def steady(weeks=12, total=100, late=5, early=3):
    return [(total - late - early, late, early)] * weeks


@pytest.mark.parametrize(
    ("recent_late", "trend"),
    [(5, "steady"), (9, "steady"), (10, "up"), (25, "up"), (1, "steady"), (0, "down")],
)
def test_share_trend_uses_percentage_points(recent_late, trend):
    weeks = steady(9, early=0) + [(100 - recent_late, recent_late, 0)] * 3
    (finding,) = run(build(weeks))

    assert finding.type == "social_late_night" and finding.numbers["trend"] == trend


def test_a_fall_is_reported_as_down():
    weeks = steady(9, late=20, early=2) + [(100 - 8, 8, 0)] * 3
    (finding,) = run(build(weeks))

    assert finding.numbers["trend"] == "down"
    assert finding.numbers["baseline_median_share_percent"] == 22.0
    assert finding.numbers["recent_median_share_percent"] == 8.0


def test_numbers_and_wording():
    weeks = steady(9, late=4, early=2) + [(100 - 24, 14, 10)] * 3
    (finding,) = run(build(weeks))
    n = finding.numbers

    assert n["recent_median_share_percent"] == 24.0 and n["baseline_median_share_percent"] == 6.0
    assert n["recent_median_early_views_per_night"] == 10.0
    assert n["baseline_median_early_views_per_night"] == 2.0
    assert n["night_window"] == "23:00-05:00" and n["window"] == "2026-W37..2026-W48"
    assert n["recent_weeks"] == ["2026-W46", "2026-W47", "2026-W48"]
    assert "Late-night share of views logged (23:00-05:00) is up" in finding.summary
    assert "median 24.0% over the last 3 weeks" in finding.summary
    assert "00:00-05:00 per night: 10 against 2" in finding.summary
    for word in ("sleep", "watched", "insomnia"):
        assert word not in finding.summary.lower().replace("not time watched", "")


def test_hour_boundaries_of_the_night_window():
    from ayin.analysis.social.common import is_night

    assert [is_night(h) for h in (22, 23, 0, 4, 5, 6)] == [False, True, True, True, False, False]


def test_weeks_with_too_few_views_are_left_out_and_counted():
    weeks = steady(8) + [(4, 1, 0)] + steady(3)  # one thin week among 12
    (finding,) = run(build(weeks))

    assert finding.numbers["weeks_left_out"] == 1
    assert "2026-W45" not in finding.numbers["share_percent_by_week"]
    assert finding.numbers["recent_weeks"] == ["2026-W46", "2026-W47", "2026-W48"]


def test_too_few_usable_weeks_gives_insufficient_data():
    (finding,) = run(build(steady(6)))

    assert finding.type == "insufficient_data"
    assert finding.numbers["analysis"] == "social_late_night_views"
    assert finding.numbers["have"] == {
        "complete_weeks_with_enough_views": 6,
        "complete_weeks": 6,
    }
    assert finding.numbers["need"] == {"complete_weeks_with_enough_views": 7}


def test_thin_weeks_count_against_the_minimum_even_when_complete():
    weeks = steady(4) + [(4, 1, 0)] * 4 + steady(4)  # 12 complete weeks, only 8 usable
    assert run(build(weeks))[0].type == "social_late_night"
    weeks = steady(4) + [(4, 1, 0)] * 6 + steady(2)  # 12 complete, 6 usable
    assert run(build(weeks))[0].type == "insufficient_data"


def test_other_streams_are_ignored():
    events = build(steady(12))
    noise = socdays("logins", MONDAY, [50] * 90, hour=2)

    assert [f.numbers for f in run(events)] == [f.numbers for f in run(events + noise)]


def test_evidence_is_a_bounded_sample_of_recent_late_night_views():
    finding = run(build(steady(9, late=20, early=10) + [(60, 25, 15)] * 3))[0]

    assert 0 < len(finding.evidence) <= 50


def test_no_stream_no_findings():
    assert run([]) == []


# --- on the fake export ------------------------------------------------------------------------


def test_the_planted_rise_in_late_nights_is_found(social_events):
    (finding,) = late_night(social_events, as_of=AS_OF)

    assert finding.numbers["trend"] == "up"
    assert (
        finding.numbers["recent_median_share_percent"]
        > 3 * finding.numbers["baseline_median_share_percent"]
        > 0
    )
    assert finding.numbers["recent_median_early_views_per_night"] > 0
    assert finding.numbers["window"] == "2026-W37..2026-W48"


def test_the_plain_export_has_a_steady_late_night_share(plain_social_events):
    (finding,) = late_night(plain_social_events, as_of=AS_OF)

    assert finding.numbers["trend"] == "steady"

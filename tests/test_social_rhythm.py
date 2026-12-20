from datetime import date, datetime, timedelta

import pytest
from factories import socev

from ayin.analysis.social.rhythm import longest_quiet_gap, rhythm_drift

MONDAY = date(2026, 9, 7)
AS_OF = date(2026, 12, 31)


def day_events(day: date, gap_start: int, gap_end: int, *, per_block: int = 15):
    """Views from 12:00 to the gap start, and from the gap end to 23:59-ish next day noon-1."""
    midnight = datetime.combine(day, datetime.min.time())
    out = []
    for block_start, block_end in ((NOON, gap_start), (gap_end, NOON + 24 * 60)):
        span = block_end - block_start
        if span <= 1:
            continue
        for k in range(per_block):
            out.append(
                socev("views", midnight + timedelta(minutes=block_start + span * k // per_block))
            )
        out.append(socev("views", midnight + timedelta(minutes=block_start + span - 1)))
    return out


NOON = 12 * 60


def build(weeks: list[tuple[int, int]], *, days_per_week: int = 7):
    """Per week (gap start, gap end) in minutes after midnight; same gap every day."""
    events = []
    for i, (start, end) in enumerate(weeks):
        monday = MONDAY + timedelta(weeks=i)
        for d in range(days_per_week):
            events += day_events(monday + timedelta(days=d), start, end)
    last = MONDAY + timedelta(weeks=len(weeks))
    for d in range(2):  # data after the last week closes its last gap
        events += day_events(last + timedelta(days=d), 1500, 1900)
    return events


def run(events, **kw):
    return rhythm_drift(events, as_of=AS_OF, **kw)


STEADY = (1500, 2000)  # 01:00 to 09:20 the next day


def test_longest_gap_is_found_inside_the_noon_window():
    day = date(2026, 9, 7)
    events = day_events(day, 1560, 2040) + [socev("views", datetime(2026, 9, 8, 12, 30))]
    locals_ = sorted(e.local for e in events)

    assert longest_quiet_gap(locals_, day, min_views=5) == (1559, 2040)


def test_a_day_with_too_few_views_or_nothing_after_it_has_no_gap():
    day = date(2026, 9, 7)
    locals_ = sorted(e.local for e in day_events(day, 1560, 2040))

    assert longest_quiet_gap(locals_, day, min_views=500) is None
    assert longest_quiet_gap(locals_, day, min_views=5) is None  # no view after the window
    assert longest_quiet_gap(locals_, day + timedelta(days=30), min_views=1) is None


def test_steady_weeks_are_steady():
    (finding,) = run(build([STEADY] * 12))

    assert finding.type == "social_rhythm_drift"
    assert finding.numbers["trend"] == "steady"
    assert finding.numbers["recent_start"] == finding.numbers["baseline_start"]


@pytest.mark.parametrize(
    ("shift", "direction"),
    [(59, "steady"), (60, "later"), (-59, "steady"), (-60, "earlier"), (150, "later")],
)
def test_shift_threshold_is_in_minutes(shift, direction):
    start, end = STEADY
    weeks = [STEADY] * 9 + [(start + shift, end + shift)] * 3
    (finding,) = run(build(weeks))

    assert finding.numbers["start_direction"] == direction
    assert finding.numbers["end_direction"] == direction
    assert finding.numbers["trend"] == ("steady" if direction == "steady" else "shifted")


def test_only_the_start_can_move():
    weeks = [STEADY] * 9 + [(STEADY[0] + 120, STEADY[1])] * 3
    (finding,) = run(build(weeks))

    assert finding.numbers["start_direction"] == "later"
    assert finding.numbers["end_direction"] == "steady"
    assert finding.numbers["start_shift_minutes"] == 120
    assert "starts later (2h00)" in finding.summary and "ends" not in finding.summary


def test_numbers_and_wording():
    weeks = [STEADY] * 9 + [(1620, 2100)] * 3
    (finding,) = run(build(weeks))
    n = finding.numbers

    assert n["baseline_start"] == "00:59"
    assert n["recent_start"] == "02:59"
    assert n["window"] == "2026-W37..2026-W48"
    assert n["recent_weeks"] == ["2026-W46", "2026-W47", "2026-W48"]
    assert "Longest quiet gap in views logged" in finding.summary
    text = (finding.summary + " ".join(finding.assumptions)).lower()
    assert "not sleep" in text
    assert "sleeping" not in text and "slept" not in text and "asleep" not in text


def test_weeks_with_too_few_active_days_are_left_out_and_counted():
    sparse = build([STEADY] * 12, days_per_week=3)
    (finding,) = run(sparse)

    assert finding.type == "insufficient_data"
    assert finding.numbers["analysis"] == "social_rhythm_drift_views"
    assert finding.numbers["have"]["complete_weeks_with_enough_days"] == 0


def test_too_few_weeks_gives_insufficient_data_with_counts():
    (finding,) = run(build([STEADY] * 5))

    assert finding.type == "insufficient_data"
    assert finding.numbers["have"] == {
        "complete_weeks_with_enough_days": 5,
        "complete_weeks": 5,
    }
    assert finding.numbers["need"] == {"complete_weeks_with_enough_days": 7}


def test_no_views_no_findings():
    assert run([]) == []


def test_other_streams_are_ignored():
    events = build([STEADY] * 12)
    noise = [socev("logins", datetime(2026, 10, 1, 3, k)) for k in range(50)]

    assert [f.numbers for f in run(events)] == [f.numbers for f in run(events + noise)]


def test_deterministic_and_fingerprint_stable_across_weeks_of_data():
    events = build([STEADY] * 12)
    a, b = run(events), run(events)

    assert a == b and a[0].fingerprint == b[0].fingerprint


def test_the_planted_drift_is_found(social_events):
    (finding,) = rhythm_drift(social_events, as_of=AS_OF)

    assert finding.numbers["trend"] == "shifted"
    assert "later" in (finding.numbers["start_direction"], finding.numbers["end_direction"])


def test_the_plain_export_is_steady(plain_social_events):
    (finding,) = rhythm_drift(plain_social_events, as_of=AS_OF)

    assert finding.numbers["trend"] == "steady"

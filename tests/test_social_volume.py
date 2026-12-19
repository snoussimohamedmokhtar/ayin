from datetime import date

import pytest
from factories import socdays

from ayin.analysis.social.volume import daily_volume

MONDAY = date(2026, 9, 7)


def weeks_of(per_day: list[int] | int, weeks: int, *, extra_day: bool = True):
    """`weeks` complete weeks of views plus one more day, so the last Sunday counts as complete."""
    counts = per_day if isinstance(per_day, list) else [per_day] * (7 * weeks)
    return socdays("views", MONDAY, counts + ([1] if extra_day else []))


def split_counts(baseline: int, recent: int, weeks: int = 12) -> list[int]:
    return [baseline] * (7 * (weeks - 4)) + [recent] * 28


def run(events, **kw):
    return daily_volume(events, as_of=date(2026, 12, 31), **kw)


def by_type(findings, kind):
    return [f for f in findings if f.type == kind]


@pytest.mark.parametrize(
    ("recent", "trend"),
    [(130, "up"), (70, "down"), (100, "steady"), (119, "steady"), (120, "up"), (80, "down")],
)
def test_trend_of_the_median_per_day(recent, trend):
    (finding, *_) = run(weeks_of(split_counts(100, recent), 12))

    assert finding.type == "social_daily_volume" and finding.numbers["trend"] == trend
    assert finding.numbers["recent_median_per_day"] == recent
    assert finding.numbers["baseline_median_per_day"] == 100


def test_the_finding_states_its_window_and_uses_careful_wording():
    (finding, *_) = run(weeks_of(100, 12))

    assert finding.numbers["window"] == "2026-W37..2026-W48"
    assert "Window 2026-W37..2026-W48" in finding.summary
    assert "views logged per day is steady" in finding.summary
    assert "watched" not in finding.summary.lower()
    assert any("not time watched" in a for a in finding.assumptions)
    assert finding.period.start == date(2026, 11, 2) and finding.period.end == date(2026, 11, 29)


def test_days_without_entries_count_as_zero():
    counts = [100] * 56 + [100, 100, 100, 0, 0, 0, 0] * 4  # recent weeks: 3 days a week

    (finding, *_) = run(weeks_of(counts, 12))

    assert finding.numbers["recent_median_per_day"] == 0 and finding.numbers["trend"] == "down"


def test_too_few_weeks_gives_insufficient_data_with_counts():
    (finding,) = run(weeks_of(100, 7))

    assert finding.type == "insufficient_data"
    assert finding.numbers["analysis"] == "social_daily_volume_views"
    assert finding.numbers["have"]["complete_weeks"] == 7
    assert finding.numbers["need"] == {"complete_weeks": 8}
    assert "Not enough data" in finding.summary


def test_exactly_the_minimum_is_enough():
    assert run(weeks_of(100, 8))[0].type == "social_daily_volume"


def test_the_last_day_is_treated_as_possibly_partial():
    events = weeks_of(100, 8, extra_day=False)  # ends on a Sunday: that week is not trusted

    assert run(events)[0].type == "insufficient_data"
    assert run(events)[0].numbers["have"]["complete_weeks"] == 7


def test_other_streams_and_other_windows_do_not_matter():
    views = weeks_of(100, 12)
    others = socdays("logins", date(2025, 1, 6), [3] * 700)

    assert [f.numbers for f in run(views)] == [f.numbers for f in run(views + others)]
    assert run(others) == []  # no views at all: nothing, not even insufficient data


def test_as_of_before_the_data_ends_uses_a_complete_last_day():
    events = weeks_of(100, 12)

    early = daily_volume(events, as_of=date(2026, 11, 22))  # the Sunday of week 11

    assert early[0].numbers["window"] == "2026-W37..2026-W47"


# --- low-volume weeks ------------------------------------------------------------------------


def with_quiet_week(week_index: int, per_day: int) -> list[int]:
    counts = [100] * 84
    counts[week_index * 7 : week_index * 7 + 7] = [per_day] * 7
    return counts


def test_a_low_volume_week_is_reported_with_its_share_of_the_median_week():
    findings = run(weeks_of(with_quiet_week(5, 10), 12))

    (quiet,) = by_type(findings, "social_quiet_week")
    assert quiet.numbers["week"] == "2026-W42" and quiet.numbers["views"] == 70
    assert quiet.numbers["median_week_views"] == 700 and quiet.numbers["percent_of_median"] == 10
    assert quiet.summary.startswith("Low-volume week: 2026-W42 had 70 views logged, 10% of the")
    assert quiet.period.start == date(2026, 10, 12) and quiet.period.end == date(2026, 10, 18)
    for word in ("because", "cause", "ill", "holiday", "sleep"):
        assert word not in quiet.summary.lower().split()


def test_a_week_just_above_the_threshold_is_not_low():
    assert by_type(run(weeks_of(with_quiet_week(5, 41), 12)), "social_quiet_week") == []
    assert len(by_type(run(weeks_of(with_quiet_week(5, 39), 12)), "social_quiet_week")) == 1


def test_normal_weeks_produce_no_quiet_week():
    assert by_type(run(weeks_of(100, 12)), "social_quiet_week") == []


def test_no_quiet_weeks_are_reported_before_enough_weeks_exist():
    events = weeks_of([100] * 7 * 4 + [10] * 7 + [100] * 7 * 3, 8)  # 8 weeks, 6 needed
    assert len(by_type(run(events), "social_quiet_week")) == 1
    short = weeks_of(with_quiet_week(2, 10)[: 7 * 5], 5)
    assert by_type(run(short, min_baseline_weeks=1), "social_quiet_week") == []


# --- identity and evidence ---------------------------------------------------------------------


def test_fingerprints_ignore_numbers_but_follow_the_week():
    a = run(weeks_of(100, 12))[0]
    b = run(weeks_of(split_counts(100, 150), 12))[0]
    c = run(weeks_of(100, 13))[0]

    assert a.fingerprint == b.fingerprint and a.fingerprint != c.fingerprint
    same = weeks_of(100, 12)
    assert run(same) == run(same)  # deterministic


def test_evidence_is_a_bounded_sample_from_the_recent_weeks():
    events = weeks_of(100, 12)
    finding = run(events)[0]
    recent = {e.event_id for e in events if date(2026, 11, 2) <= e.day <= date(2026, 11, 29)}

    assert 0 < len(finding.evidence) <= 50 and set(finding.evidence) <= recent


# --- on the fake export ------------------------------------------------------------------------


def test_the_planted_low_volume_week_is_found_and_only_that_one(social_events):
    findings = daily_volume(social_events, as_of=date(2026, 12, 31))

    (quiet,) = by_type(findings, "social_quiet_week")
    assert quiet.numbers["week"] == "2026-W42" and quiet.numbers["percent_of_median"] < 40
    trend = by_type(findings, "social_daily_volume")[0]
    assert trend.numbers["window"] == "2026-W37..2026-W48"


def test_the_plain_export_has_a_steady_volume_and_no_low_week(plain_social_events):
    findings = daily_volume(plain_social_events, as_of=date(2026, 12, 31))

    assert [f.type for f in findings] == ["social_daily_volume"]
    assert findings[0].numbers["trend"] == "steady"

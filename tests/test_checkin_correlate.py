import random
from datetime import date, datetime, timedelta

import pytest
from factories import socev

from ayin.analysis.checkin.correlate import checkin_associations
from ayin.checkins import Checkin

M = date(2026, 9, 7)  # a Monday: the first day with check-ins
AS_OF = date(2027, 12, 31)


def build_events(weeks, *, seed=1):
    """Daily view counts of 25-90 from the day before M to the day after the last week."""
    rng = random.Random(seed)
    counts = {}
    events = []
    for i in range(-1, 7 * weeks + 1):
        day = M + timedelta(days=i)
        counts[day] = rng.randint(25, 90) if 0 <= i < 7 * weeks else 30
        base = datetime.combine(day, datetime.min.time()).replace(hour=12)
        events += [socev("views", base + timedelta(seconds=30 * k)) for k in range(counts[day])]
    return events, counts


def level(count):  # 25..90 -> 1..5
    return 1 + min(4, (count - 25) * 5 // 66)


def checkins(weeks, mood, energy, *, skip=()):
    return [
        Checkin(M + timedelta(days=i), mood(M + timedelta(days=i)), energy(M + timedelta(days=i)))
        for i in range(7 * weeks)
        if M + timedelta(days=i) not in skip
    ]


def by_type(findings):
    out = {}
    for f in findings:
        out.setdefault(f.type, []).append(f)
    return out


def noise(seed):
    rng = random.Random(seed)
    return lambda day: rng.randint(1, 5)


def run(events, items, **kw):
    return checkin_associations(events, items, as_of=AS_OF, **kw)


@pytest.fixture(scope="module")
def planted():
    events, counts = build_events(10)
    items = checkins(10, lambda d: level(counts[d]), noise(5))
    return events, counts, items


def test_a_planted_same_day_association_is_found(planted):
    events, _counts, items = planted
    found = by_type(run(events, items))
    keyed = {
        (f.numbers["feature"], f.numbers["outcome"], f.numbers["lag_days"]): f
        for f in found["checkin_association"]
    }

    f = keyed[("views_logged", "mood", 0)]
    assert f.numbers["rho"] > 0.8 and f.numbers["p_value"] <= f.numbers["p_limit"]
    assert f.numbers["complete_weeks"] == 10 and f.numbers["n_days"] == 70
    assert ("views_logged", "energy", 0) not in keyed  # energy is noise here


def test_every_finding_shows_the_number_of_tested_pairs(planted):
    found = run(*planted[:1], planted[2])
    tested = {f.numbers["tested_pairs"] for f in found}

    assert len(tested) == 1 and 2 <= next(iter(tested)) <= 20
    n = next(iter(tested))
    for f in found:
        assert f"{n} pairs" in f.summary
    assert found[-1].type == "checkin_summary"
    assert found[0].numbers["p_limit"] == pytest.approx(0.05 / n, abs=1e-5)


def test_wording_says_associated_with_and_never_causes(planted):
    for f in run(planted[0], planted[2]):
        text = (f.summary + " ".join(f.assumptions)).lower().replace("not causes", "")
        assert "associated" in text or f.type == "checkin_summary"
        for banned in ("causes", "because", "leads to", "makes you", "due to"):
            assert banned not in text
    assoc = next(f for f in run(planted[0], planted[2]) if f.type == "checkin_association")
    assert "associated with" in assoc.summary and "not a cause" in assoc.summary


def test_summary_counts_tested_and_found(planted):
    found = by_type(run(planted[0], planted[2]))
    (summary,) = found["checkin_summary"]

    assert summary.numbers["associations"] == len(found["checkin_association"])
    assert summary.numbers["tested_pairs"] == len(summary.numbers["pairs"])
    assert summary.numbers["paired_days"] == 70 and summary.numbers["check_ins"] == 70
    assert "passed" in summary.summary and "tested" in summary.summary


def test_no_association_means_none_reported_but_the_summary_says_how_many_were_tested():
    events, _ = build_events(10)
    items = checkins(10, noise(11), noise(12))
    found = by_type(run(events, items))

    assert "checkin_association" not in found
    (summary,) = found["checkin_summary"]
    assert summary.numbers["associations"] == 0 and summary.numbers["tested_pairs"] >= 2
    assert "none passed" in summary.summary


def test_next_day_association():
    events, counts = build_events(10, seed=2)
    items = checkins(
        10, noise(21), lambda d: level(counts.get(d - timedelta(days=1), 57))
    )  # energy follows the previous day's views
    found = by_type(run(events, items))
    keyed = {
        (f.numbers["feature"], f.numbers["outcome"], f.numbers["lag_days"])
        for f in found["checkin_association"]
    }

    assert ("views_logged", "energy", 1) in keyed
    assert ("views_logged", "energy", 0) not in keyed
    sentence = next(f.summary for f in found["checkin_association"] if f.numbers["lag_days"] == 1)
    assert sentence.startswith("Energy the next day is associated with")


def test_negative_association_reads_lower():
    events, counts = build_events(10, seed=3)
    items = checkins(10, lambda d: 6 - level(counts[d]), noise(31))
    found = by_type(run(events, items))
    f = next(
        f
        for f in found["checkin_association"]
        if (f.numbers["feature"], f.numbers["outcome"]) == ("views_logged", "mood")
    )

    assert (
        f.numbers["rho"] < -0.8
        and "mood tends to be lower when views logged is higher" in f.summary
    )


def test_a_weekday_pattern_shared_by_both_is_not_an_association():
    rng = random.Random(41)
    weekday = {0: 30, 1: 35, 2: 40, 3: 50, 4: 70, 5: 85, 6: 90}
    events = []
    counts = {}
    for i in range(-1, 71):
        day = M + timedelta(days=i)
        counts[day] = weekday[day.weekday()] + (rng.randint(-3, 3) if 0 <= i < 70 else 0)
        base = datetime.combine(day, datetime.min.time()).replace(hour=12)
        events += [socev("views", base + timedelta(seconds=30 * k)) for k in range(counts[day])]
    mood = {0: 1, 1: 2, 2: 2, 3: 3, 4: 4, 5: 5, 6: 5}
    items = checkins(10, lambda d: mood[d.weekday()], lambda d: rng.randint(1, 5))
    found = by_type(run(events, items))

    assert "checkin_association" not in found


def test_below_six_complete_weeks_is_insufficient_with_counts():
    events, counts = build_events(5)
    items = checkins(5, lambda d: level(counts[d]), noise(5))
    (f,) = run(events, items)

    assert f.type == "insufficient_data"
    assert f.numbers["analysis"] == "checkin_associations"
    assert f.numbers["have"] == {"check_ins": 35, "paired_days": 35, "complete_weeks": 5}
    assert f.numbers["need"] == {"complete_weeks": 6, "paired_days": 42}


def test_six_weeks_is_the_first_count_that_can_give_a_result():
    events, counts = build_events(6)
    items = checkins(6, lambda d: level(counts[d]), noise(5))
    found = by_type(run(events, items))

    assert "insufficient_data" not in found and "checkin_summary" in found


def test_fewer_than_twenty_one_days_tests_nothing():
    events, counts = build_events(2)
    items = checkins(2, lambda d: level(counts[d]), noise(5))
    (f,) = run(events, items)

    assert f.type == "insufficient_data" and f.numbers["have"]["complete_weeks"] == 0


def test_a_week_with_a_missing_checkin_is_left_out_of_the_test():
    events, counts = build_events(10)
    skip = {M + timedelta(days=17)}  # one day in week 3
    items = checkins(10, lambda d: level(counts[d]), noise(5), skip=skip)
    found = by_type(run(events, items))

    assert {f.numbers["complete_weeks"] for f in found["checkin_association"]} == {9}
    assert found["checkin_summary"][0].numbers["most_complete_weeks"] == 9


def test_no_checkins_no_findings_and_no_social_data_is_insufficient():
    events, _ = build_events(10)
    assert run(events, []) == []
    (f,) = run([], [Checkin(M, 3, 3)])
    assert f.type == "insufficient_data" and f.numbers["have"]["paired_days"] == 0


def test_checkins_after_as_of_are_ignored(planted):
    events, _counts, items = planted
    cut = M + timedelta(days=34)  # 5 complete weeks
    (f,) = checkin_associations(events, items, as_of=cut)

    assert f.type == "insufficient_data" and f.numbers["have"]["check_ins"] == 35


def test_deterministic_and_fingerprints_do_not_depend_on_the_numbers(planted):
    events, counts, items = planted
    first, second = run(events, items), run(events, items)

    assert first == second
    more = checkins(10, lambda d: level(counts[d]), noise(99))
    changed = {f.fingerprint for f in run(events, more) if f.type == "checkin_association"}
    shared = {f.fingerprint for f in first if f.type == "checkin_association"}
    assert shared & changed  # the same pair keeps its id when the numbers move


def test_the_minimum_rho_and_days_are_parameters(planted):
    events, _counts, items = planted
    strict = by_type(run(events, items, min_rho=0.99))

    assert "checkin_association" not in strict
    assert run(events, items, min_days=100)[0].type == "insufficient_data"


def test_a_slow_shift_between_weeks_is_flagged_as_weaker_within_weeks():
    rng = random.Random(51)
    events, counts = [], {}
    for i in range(-1, 71):
        day = M + timedelta(days=i)
        week = max(i, 0) // 7
        counts[day] = 25 + week * 6 + rng.randint(0, 5) if 0 <= i < 70 else 30
        base = datetime.combine(day, datetime.min.time()).replace(hour=12)
        events += [socev("views", base + timedelta(seconds=30 * k)) for k in range(counts[day])]
    items = checkins(
        10, lambda d: 1 + min(4, ((d - M).days // 7) // 2), lambda d: rng.randint(1, 5)
    )
    found = by_type(run(events, items))
    hit = [
        f
        for f in found.get("checkin_association", [])
        if (f.numbers["feature"], f.numbers["outcome"]) == ("views_logged", "mood")
    ]

    assert hit and hit[0].numbers["weaker_within_weeks"] is True
    assert "Within weeks the association is much weaker" in hit[0].summary

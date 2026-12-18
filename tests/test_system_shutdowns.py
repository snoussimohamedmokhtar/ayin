from dataclasses import replace
from datetime import date, timedelta

from factories import day_session, sysev

from ayin.analysis.findings import fingerprint
from ayin.analysis.system.data import load_system_events
from ayin.analysis.system.shutdowns import unexpected_shutdowns
from ayin.generators import fake_winlog as fake

AS_OF = date(2026, 11, 29)


def _by_type(findings):
    result = {}
    for finding in findings:
        result.setdefault(finding.type, []).append(finding)
    return result


def _weeks(n_weeks, shutdown_days=(), first_monday=date(2026, 9, 7)):
    events = []
    for i in range(n_weeks):
        for d in range(5):
            day = first_monday + timedelta(weeks=i, days=d)
            events += day_session(day.isoformat())
            if day in shutdown_days:
                events += [sysev(f"{day.isoformat()} 19:00", "boot"),
                           sysev(f"{day.isoformat()} 19:00:06", "unexpected_shutdown"),
                           sysev(f"{day.isoformat()} 20:00", "shutdown")]
    return events


def test_planted_pair_in_one_week_is_a_cluster(winlog_db):
    events = load_system_events(winlog_db)

    found = _by_type(unexpected_shutdowns(events, as_of=AS_OF))

    (cluster,) = found["shutdown_cluster"]
    assert cluster.numbers == {
        "count": 2, "first_day": "2026-10-13", "last_day": "2026-10-15", "days": 3,
    }
    first = next(e for e in events if e.type == "unexpected_shutdown")
    assert cluster.fingerprint == fingerprint("shutdown_cluster", {"first": first.ref})
    assert "reported" in cluster.assumptions[0]


def test_count_finding_on_the_fake_data_does_not_claim_a_trend(winlog_db):
    found = _by_type(unexpected_shutdowns(load_system_events(winlog_db), as_of=AS_OF))

    (counts,) = found["unexpected_shutdowns"]
    n = counts.numbers
    assert (n["total"], n["recent_total"], n["baseline_total"]) == (2, 0, 2)
    assert n["trend"] is None  # 2 events are too few for a trend
    assert n["by_month"] == {"2026-10": 2}
    assert "too few (2) to call a trend" in counts.summary
    assert sum(n["by_week"].values()) == 2 and "2026-W40" not in n["by_week"]  # empty week


def test_trend_up_when_recent_weeks_have_more():
    days = {date(2026, 11, 2), date(2026, 11, 9), date(2026, 11, 11), date(2026, 11, 17)}

    found = _by_type(unexpected_shutdowns(_weeks(12, days), as_of=date(2026, 11, 29)))

    (counts,) = found["unexpected_shutdowns"]
    assert counts.numbers["trend"] == "up"
    assert len(found["shutdown_cluster"]) == 1  # Nov 9 and 11
    assert (counts.numbers["recent_total"], counts.numbers["baseline_total"]) == (4, 0)


def test_trend_down_and_flat():
    early = {date(2026, 9, 8), date(2026, 9, 15), date(2026, 9, 22), date(2026, 10, 6)}
    (down,) = unexpected_shutdowns(_weeks(12, early), as_of=date(2026, 11, 29))
    assert down.numbers["trend"] == "down"

    spread = {date(2026, 9, 8), date(2026, 10, 1), date(2026, 10, 20), date(2026, 11, 17)}
    (flat,) = unexpected_shutdowns(_weeks(12, spread), as_of=date(2026, 11, 29))
    assert flat.numbers["trend"] == "flat"


def test_cluster_window_and_minimum_are_parameters():
    days = {date(2026, 9, 8), date(2026, 9, 17)}  # 9 days apart
    events = _weeks(12, days)

    assert "shutdown_cluster" not in _by_type(unexpected_shutdowns(events, as_of=AS_OF))
    wide = _by_type(unexpected_shutdowns(events, as_of=AS_OF, cluster_days=10))
    assert wide["shutdown_cluster"][0].numbers["count"] == 2
    three = _by_type(unexpected_shutdowns(events, as_of=AS_OF, cluster_days=10, cluster_min=3))
    assert "shutdown_cluster" not in three


def test_too_few_weeks_gives_insufficient_data_but_clusters_are_still_facts():
    days = {date(2026, 9, 8), date(2026, 9, 9)}

    found = _by_type(unexpected_shutdowns(_weeks(3, days), as_of=date(2026, 9, 27)))

    (insufficient,) = found["insufficient_data"]
    assert insufficient.numbers["have"] == {"complete_weeks_with_use": 3}
    assert insufficient.numbers["need"] == {"complete_weeks_with_use": 8}
    assert len(found["shutdown_cluster"]) == 1
    assert "unexpected_shutdowns" not in found


def test_survives_a_rebuild(winlog_db):
    events = load_system_events(winlog_db)
    rebuilt = [replace(e, event_id=e.event_id + 7_000) for e in reversed(events)]

    def prints(evs):
        return [(f.fingerprint, f.numbers) for f in unexpected_shutdowns(evs, as_of=AS_OF)]

    assert prints(rebuilt) == prints(events)


def test_data_after_as_of_is_ignored(winlog_db):
    events = load_system_events(winlog_db)

    found = _by_type(unexpected_shutdowns(events, as_of=date(2026, 10, 13)))

    assert "shutdown_cluster" not in found  # only the first of the pair is visible


def test_no_events():
    assert unexpected_shutdowns([], as_of=AS_OF) == []


def test_planted_dates_match_the_generator():
    assert [m.date() for m in fake.UNEXPECTED_SHUTDOWNS] == [
        date(2026, 10, 13), date(2026, 10, 15),
    ]

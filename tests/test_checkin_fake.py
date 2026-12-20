"""The fake check-ins against the fake TikTok export: planted and no-association variants."""

from datetime import date, datetime

import pytest
from cli_helpers import SAMPLES, ok

from ayin.analysis.checkin.correlate import checkin_associations
from ayin.analysis.checkin.features import daily_features
from ayin.checkins import Checkin, count_checkins, save_checkin
from ayin.db import get_connection
from ayin.generators.fake_checkins import fake_checkins

AS_OF = date(2026, 12, 31)
JSON_SAMPLE = SAMPLES / "social" / "fake_tiktok.json"


@pytest.fixture(scope="module")
def features(social_events):
    return daily_features(social_events)


@pytest.fixture(scope="module")
def planted(social_events, features):
    return checkin_associations(
        social_events, fake_checkins(features, planted=True), as_of=AS_OF, features=features
    )


def keys(findings):
    return {
        (f.numbers["feature"], f.numbers["outcome"], f.numbers["lag_days"])
        for f in findings
        if f.type == "checkin_association"
    }


def test_one_valid_checkin_per_day_with_views_and_it_is_repeatable(features):
    first = fake_checkins(features, planted=True)

    assert first == fake_checkins(features, planted=True)
    assert fake_checkins(features, planted=True) != fake_checkins(features, planted=False)
    assert len(first) == len({c.day for c in first}) == 84
    assert all(isinstance(c, Checkin) and 1 <= c.mood <= 5 and 1 <= c.energy <= 5 for c in first)
    assert {c.mood for c in first} == {1, 2, 3, 4, 5}


def test_the_planted_associations_are_found(planted):
    found = keys(planted)

    assert ("views_logged", "mood", 0) in found
    assert ("late_night_share", "energy", 1) in found


def test_planted_directions_and_strength(planted):
    by_key = {
        (f.numbers["feature"], f.numbers["outcome"], f.numbers["lag_days"]): f
        for f in planted
        if f.type == "checkin_association"
    }

    assert by_key[("views_logged", "mood", 0)].numbers["rho"] > 0.7
    assert by_key[("late_night_share", "energy", 1)].numbers["rho"] < -0.7
    assert (
        "energy tends to be lower when the late-night share of views logged is higher"
        in by_key[("late_night_share", "energy", 1)].summary
    )
    for f in by_key.values():
        assert f.numbers["tested_pairs"] == 20 and f.numbers["p_value"] <= f.numbers["p_limit"]


def test_unrelated_features_are_not_reported(planted):
    found = keys(planted)

    assert not any(feature == "dm_late_sent" for feature, _, _ in found)
    assert ("views_logged", "energy", 0) not in found
    assert ("late_night_share", "mood", 0) not in found
    summary = planted[-1]
    assert summary.type == "checkin_summary"
    assert summary.numbers["tested_pairs"] == 20 and summary.numbers["paired_days"] == 84


@pytest.mark.parametrize("which", ["social_events", "plain_social_events"])
def test_the_no_association_variant_reports_nothing(which, request):
    events = request.getfixturevalue(which)
    feats = daily_features(events)
    found = checkin_associations(
        events, fake_checkins(feats, planted=False), as_of=AS_OF, features=feats
    )

    assert not keys(found)
    (summary,) = found
    assert summary.numbers["associations"] == 0 and summary.numbers["tested_pairs"] >= 10
    assert "none passed" in summary.summary


def test_false_positives_over_many_independent_check_in_sets_stay_near_five_percent(
    plain_social_events,
):
    feats = daily_features(plain_social_events)
    runs = 24
    families = sum(
        any(
            f.type == "checkin_association"
            for f in checkin_associations(
                plain_social_events,
                fake_checkins(feats, planted=False, seed=seed),
                as_of=AS_OF,
                features=feats,
                permutations=999,
            )
        )
        for seed in range(300, 300 + runs)
    )

    assert families <= 4  # expected about 1 in 24 (5% across the whole family of pairs)


def test_end_to_end_through_the_cli_with_planted_check_ins(data_dir, ayin, social_events, features):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    ok(ayin("social", "import", JSON_SAMPLE))
    conn = get_connection(str(data_dir / "ayin.db"))
    for c in fake_checkins(features, planted=True):
        save_checkin(conn, c.day, c.mood, c.energy, now=datetime(2026, 12, 2))
    assert count_checkins(conn) == 84
    conn.close()

    out = ok(ayin("analyze"))
    assert "checkin: 2026-09-08..2026-11-30, 84 events" in out
    listing = ok(ayin("insights", "list", "--type", "checkin_association"))
    assert "checkin_association" in listing and "views_logged" not in listing
    assert "checkin_summary" in ok(ayin("insights", "list", "--type", "checkin_summary"))

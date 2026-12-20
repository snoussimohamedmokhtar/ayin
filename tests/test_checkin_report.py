"""The CHECK-INS section of `ayin report`, through the real CLI."""

from datetime import datetime

import pytest
from cli_helpers import PROFILE, SAMPLES, YEAR, ok

from ayin.analysis.checkin.features import daily_features
from ayin.analysis.social.data import load_social_events
from ayin.checkins import save_checkin
from ayin.db import get_connection
from ayin.generators.fake_checkins import fake_checkins

JSON_SAMPLE = SAMPLES / "social" / "fake_tiktok.json"
NOW = datetime(2026, 12, 2)


def flat(text: str) -> str:
    return " ".join(text.split())


def checkin_section(report: str) -> str:
    return report[report.index("CHECK-INS") :]


@pytest.fixture
def social(data_dir, ayin):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    ok(ayin("social", "import", JSON_SAMPLE))
    return data_dir


def fill(data_dir, *, planted=True, keep=None):
    conn = get_connection(str(data_dir / "ayin.db"))
    items = fake_checkins(daily_features(load_social_events(conn)), planted=planted)
    for c in items[:keep]:
        save_checkin(conn, c.day, c.mood, c.energy, now=NOW)
    conn.close()
    return items


def test_the_section_lists_counts_the_summary_and_each_association(social, ayin):
    fill(social)
    ok(ayin("analyze"))
    report = ok(ayin("report", "--month", "2026-11"))
    section = flat(checkin_section(report))

    assert "checkin" in report.split("CHECK-INS")[0].split("Sources:")[1]
    assert "84 check-ins on file, 30 of them in 2026-11." in section
    assert "20 pairs of daily social features and mood or energy" in section
    assert "4 passed" in section and "across 20 pairs tested" in section
    assert "Mood on the same day is associated with views logged" in section
    assert "Energy the next day is associated with the late-night share of views" in section
    assert "not a cause" in section and "Mood and energy values are not shown" in section


def test_scores_never_reach_the_report(social, ayin):
    fill(social)
    ok(ayin("analyze"))
    before = ok(ayin("report", "--month", "2026-11"))
    conn = get_connection(str(social / "ayin.db"))
    conn.execute("UPDATE checkins SET mood = 6 - mood, energy = 6 - energy")  # flip every score
    conn.commit()
    conn.close()

    assert ok(ayin("report", "--month", "2026-11")) == before
    section = checkin_section(before).lower()
    for word in ("median", "average", "mean ", "typical"):
        assert word not in section


def test_the_count_for_the_month_follows_the_month(social, ayin):
    fill(social)
    ok(ayin("analyze"))

    assert "84 check-ins on file, 31 of them in 2026-10." in flat(
        ok(ayin("report", "--month", "2026-10"))
    )
    assert "84 check-ins on file, 0 of them in 2026-05." in flat(
        ok(ayin("report", "--month", "2026-05"))
    )


def test_too_little_data_says_how_much_is_missing(social, ayin):
    fill(social, keep=35)
    ok(ayin("analyze"))
    section = flat(checkin_section(ok(ayin("report", "--month", "2026-09"))))

    assert "35 check-ins on file" in section
    assert "Not enough data for associations between check-ins and daily social features" in section
    assert "complete weeks" in section and "need 6 complete weeks, 42 paired days" in section


def test_no_association_says_so_and_still_shows_the_tested_pairs(social, ayin):
    fill(social, planted=False)
    ok(ayin("analyze"))
    section = flat(checkin_section(ok(ayin("report", "--month", "2026-11"))))

    assert "none passed" in section and "20 pairs" in section
    assert "is associated with" not in section


def test_a_dismissed_association_leaves_the_report(social, ayin):
    fill(social)
    ok(ayin("analyze"))
    listing = ok(ayin("insights", "list", "--type", "checkin_association"))
    short = next(
        w.strip("[]")
        for w in listing.split()
        if len(w.strip("[]")) == 8 and w.strip("[]").isalnum()
    )
    ok(ayin("insights", "dismiss", short))
    section = flat(checkin_section(ok(ayin("report", "--month", "2026-11"))))

    assert section.count("is associated with") == 3


def test_without_check_ins_there_is_no_section(social, ayin):
    ok(ayin("analyze"))

    assert "CHECK-INS" not in ok(ayin("report", "--month", "2026-11"))


def test_check_ins_alone_are_not_enough_to_analyse(data_dir, ayin):
    ok(ayin("checkin", "--mood", "3", "--energy", "3", "--date", "2026-11-03"))
    code, _out, err = ayin("analyze")

    assert code == 1 and "No data yet" in err


def test_bank_social_and_check_ins_report_together_without_changing_the_bank_part(social, ayin):
    ok(ayin("import", *YEAR, *PROFILE))
    ok(ayin("link"))
    ok(ayin("analyze"))
    without = ok(ayin("report", "--month", "2026-11"))
    fill(social)
    ok(ayin("analyze"))
    with_checkins = ok(ayin("report", "--month", "2026-11"))

    def bank_part(text):
        return text[text.index("SUMMARY 2026-11") : text.index("SOCIAL ACTIVITY")]

    assert bank_part(with_checkins) == bank_part(without)
    assert "SUMMARY 2026-11" in with_checkins and "CHECK-INS" in with_checkins
    assert "CHECK-INS" not in without


def test_check_ins_are_not_mistaken_for_bank_data(social, ayin):
    fill(social)
    ok(ayin("analyze"))
    report = ok(ayin("report", "--month", "2026-11"))

    assert "SUMMARY 2026-11" not in report and "PRICE CHANGES" not in report


def test_the_report_is_identical_when_rendered_twice(social, ayin):
    fill(social)
    ok(ayin("analyze"))

    assert ok(ayin("report", "--month", "2026-11")) == ok(ayin("report", "--month", "2026-11"))

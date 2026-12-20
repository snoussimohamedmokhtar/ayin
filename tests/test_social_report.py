"""`ayin analyze` and `ayin report` on the fake TikTok export, through the real CLI."""

import pytest
from cli_helpers import SAMPLES, ok

from ayin.cli import INSIGHT_TYPES

JSON_SAMPLE = SAMPLES / "social" / "fake_tiktok.json"


@pytest.fixture
def analysed(data_dir, ayin):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    ok(ayin("social", "import", JSON_SAMPLE))
    return ok(ayin("analyze"))


def flat(text: str) -> str:
    return " ".join(text.split())


def test_analyze_covers_every_social_stream_and_lists_the_types(analysed, ayin):
    assert "social:views" in analysed and "social:dm" in analysed
    listing = ok(ayin("insights", "list", "--type", "social_sessions"))
    assert "social_sessions" in listing or "sessions" in listing
    for kind in (
        "social_daily_volume",
        "social_quiet_week",
        "social_late_night",
        "social_rhythm_drift",
        "social_rewatch",
        "social_sessions",
        "social_long_session",
        "social_checking_frequency",
        "social_dm_rhythm",
        "social_network_growth",
    ):
        assert kind in INSIGHT_TYPES


def test_the_report_has_a_social_section_and_no_bank_sections(analysed, ayin):
    report = ok(ayin("report", "--month", "2026-11"))
    section = flat(report[report.index("SOCIAL ACTIVITY IN 2026-11") :])

    assert "Sources:" in report and "social:views" in report
    assert "SUMMARY 2026-11" not in report and "PRICE CHANGES" not in report
    assert "Late-night share of views logged (23:00-05:00) is up" in section
    assert "Estimated view sessions per week" in section
    assert "Login events (likely app opens)" in section
    assert "Followers added per month" in section and "Direct messages, last 4 weeks" in section
    assert "not time watched" in section


def test_low_volume_week_appears_in_its_own_month_only(analysed, ayin):
    october = flat(ok(ayin("report", "--month", "2026-10")))
    november = flat(ok(ayin("report", "--month", "2026-11")))

    assert "Low-volume week: 2026-W42" in october
    assert "Low-volume week" not in november.split("SOCIAL ACTIVITY")[1]
    assert "no low-volume week in this month" in november
    assert "1 low-volume week from other months is still new" in november


def test_the_report_is_identical_when_rendered_twice(analysed, ayin):
    assert ok(ayin("report", "--month", "2026-11")) == ok(ayin("report", "--month", "2026-11"))


def test_a_dismissed_social_insight_leaves_the_report(analysed, ayin):
    listing = ok(ayin("insights", "list", "--type", "social_late_night"))
    short = next(word.strip("[]") for word in listing.split() if len(word.strip("[]")) == 8)
    ok(ayin("insights", "dismiss", short))

    assert "Late-night share of views" not in ok(ayin("report", "--month", "2026-11"))

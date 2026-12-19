"""End to end: `ayin social import/stats` on the fake TikTok export."""

import json
import re

import pytest
from cli_helpers import PROFILE, SAMPLES, YEAR, ok

from ayin.generators import fake_tiktok as fake

SOCIAL = SAMPLES / "social"
JSON_SAMPLE = SOCIAL / "fake_tiktok.json"
ZIP_SAMPLE = SOCIAL / "fake_tiktok.zip"


@pytest.fixture
def configured(data_dir):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    return data_dir


def all_output(*results) -> str:
    return "\n".join(f"{out}\n{err}" for _code, out, err in results)


def test_import_stats_and_reimport(configured, ayin):
    first = ok(ayin("social", "import", JSON_SAMPLE))
    _, truth = fake.build_export()

    assert f"views: {truth.counts['views']:,} found, {truth.counts['views']:,} imported" in first
    assert "0 updated, 0 unchanged, 0 errors" in first
    assert "logins vs views: best-matching shift +0 h" in first
    assert "warning" not in first

    stats = ok(ayin("social", "stats"))
    assert f"views: {truth.counts['views']:,} records over " in stats
    assert f"sent {truth.dm_sent:,}, received {truth.dm_received:,}" in stats
    assert "hours 00-11" in stats and "hours 12-23" in stats
    assert "live_comments:" in stats and "off_tiktok:" in stats

    again = ok(ayin("social", "import", ZIP_SAMPLE))  # the zip holds the same export
    assert "0 imported, 0 updated" in again
    assert ok(ayin("social", "stats")) == stats


def test_no_marker_reaches_any_output_or_the_database(configured, ayin):
    results = [
        ayin("social", "import", ZIP_SAMPLE),
        ayin("social", "stats"),
        ayin("social", "import", ZIP_SAMPLE),
        ayin("inspect", ZIP_SAMPLE),
    ]
    text = all_output(*results)
    dump = "\n".join(__import__("sqlite3").connect(configured / "ayin.db").iterdump())

    for prefix in fake.MARKER_PREFIXES:
        assert prefix not in text and prefix not in dump, prefix
    assert (configured / "social_secret.key").stat().st_size == 32


def test_local_offset_is_required_and_explained(data_dir, ayin):
    code, out, err = ayin("social", "import", JSON_SAMPLE)

    assert code == 2 and out == ""
    assert "local_offset is not set" in err and "settings.toml" in err


def test_changing_the_zone_updates_in_place(configured, ayin):
    ok(ayin("social", "import", JSON_SAMPLE))
    (configured / "settings.toml").write_text('local_offset = "+02:00"\n')

    out = ok(ayin("social", "import", JSON_SAMPLE))

    _, truth = fake.build_export()
    n = truth.counts["logins"]
    assert f"logins: {n:,} found, 0 imported, {n:,} updated, 0 unchanged, 0 errors" in out
    assert "0 updated" not in out.split("views:")[1].split("\n")[0]


def test_lost_secret_is_refused_with_a_restore_message(configured, ayin):
    ok(ayin("social", "import", JSON_SAMPLE))
    (configured / "social_secret.key").unlink()

    code, _, err = ayin("social", "import", JSON_SAMPLE)

    assert code == 1 and "Restore social_secret.key from your backup" in err
    assert not (configured / "social_secret.key").exists()


def test_bad_records_show_stream_index_and_field_only(configured, ayin, tmp_path):
    doc, _ = fake.build_export()
    fake.sections(doc)["Activity"]["Login History"]["LoginHistoryList"][0]["Date"] = "ZZTEXT nope"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(doc))

    code, out, err = ayin("social", "import", bad)

    assert (
        code == 0
        and "stream 'logins', field 'Date': not a recognised time (1 records, first #1)" in out
    )
    assert "ZZTEXT" not in out + err


def test_empty_stats(configured, ayin):
    assert "No social events yet" in ok(ayin("social", "stats"))


def test_missing_or_ambiguous_input(configured, ayin, tmp_path):
    assert ayin("social", "import", tmp_path / "nope.json")[0] == 1
    assert ayin("social", "import", JSON_SAMPLE, "--platform", "nope")[0] == 2


BANK_TYPES = ("monthly_summary", "recurring", "price_change", "missed_recurring", "anomaly")


def bank_listing(ayin) -> str:
    args = [x for kind in (*BANK_TYPES, "cashflow_projection") for x in ("--type", kind)]
    return ok(ayin("insights", "list", *args))


def bank_part(report: str) -> str:
    """The bank sections of a report: from SUMMARY up to the first non-bank section."""
    body = report.split("SUMMARY", 1)[1]
    return re.split(r"\n(?:SYSTEM|SOCIAL) ACTIVITY", body)[0]


def test_bank_results_do_not_change_when_social_data_exists(configured, ayin):
    ok(ayin("import", *YEAR, *PROFILE))
    ok(ayin("link"))
    ok(ayin("analyze"))
    report, listing = bank_part(ok(ayin("report"))), bank_listing(ayin)

    ok(ayin("social", "import", JSON_SAMPLE))
    ok(ayin("analyze"))

    assert bank_part(ok(ayin("report"))) == report
    assert bank_listing(ayin) == listing


def test_username_override_from_settings_is_used_but_never_shown_or_stored(configured, ayin):
    doc, truth = fake.build_export()
    del fake.sections(doc)["Profile Info"]["ProfileMap"]["userName"]
    path = configured.parent / "no_name.json"
    path.write_text(json.dumps(doc))

    code, _, err = ayin("social", "import", path)
    assert code == 1 and "settings.toml" in err and "nothing was imported" in err

    (configured / "settings.toml").write_text(
        f'local_offset = "+01:00"\nusername = "{fake.SELF_NAME}"\n'
    )
    results = [ayin("social", "import", path), ayin("social", "stats")]
    out = results[0][1]

    assert results[0][0] == 0 and "using the username from settings.toml" in out
    assert f"sent {truth.dm_sent:,}, received {truth.dm_received:,}" in results[1][1]
    dump = "\n".join(__import__("sqlite3").connect(configured / "ayin.db").iterdump())
    assert fake.SELF_NAME.lower() not in (all_output(*results) + dump).lower()

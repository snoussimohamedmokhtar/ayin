"""--dry-run, and the enum repetition rule. Fake data only, through the real CLI."""

import json
import sqlite3

import pytest
from cli_helpers import ok

from ayin.generators import fake_tiktok as fake
from ayin.social.connector import SocialImportError, import_social
from ayin.social.mapping import load_mapping

OFFSET = "+01:00"


@pytest.fixture
def configured(data_dir):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    return data_dir


def write(tmp_path, doc, name="x.json"):
    path = tmp_path / name
    path.write_text(json.dumps(doc))
    return path


def events(doc):
    return fake.sections(doc)["Off TikTok Activity"]["OffTikTokActivityDataList"]


def refused(db_conn, tmp_path, doc, match):
    with pytest.raises(SocialImportError, match=match) as exc:
        import_social(db_conn, write(tmp_path, doc), load_mapping("tiktok"), OFFSET)
    assert db_conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    for prefix in fake.MARKER_PREFIXES:
        assert prefix not in str(exc.value)
    return str(exc.value)


# --- the enum rule ------------------------------------------------------------------------------


def test_the_fake_event_field_has_many_distinct_values_that_repeat():
    values = [r["Event"] for r in events(fake.build_export()[0])]

    assert 40 <= len(set(values)) <= 50
    assert len(values) / len(set(values)) >= 20


def test_many_names_that_repeat_are_accepted(data_dir, db_conn, tmp_path):
    doc, truth = fake.build_export()

    result = import_social(db_conn, write(tmp_path, doc), load_mapping("tiktok"), OFFSET)

    assert {s.name: s.inserted for s in result.streams}["off_tiktok"] == truth.counts["off_tiktok"]


def test_names_that_rarely_repeat_are_refused_without_echoing_values(data_dir, db_conn, tmp_path):
    doc, _ = fake.build_export()
    for i, record in enumerate(events(doc)[:200]):  # 200 records, 50 names: average 4
        record["Event"] = f"ZZTEXT_free_text_{i % 50}"
    for record in events(doc)[200:]:
        record["Event"] = "EVENT_APP_OPEN"
    # trim to 200 records so the average really is 4 per name
    fake.sections(doc)["Off TikTok Activity"]["OffTikTokActivityDataList"] = events(doc)[:200]
    fake.sections(doc)["Activity"]["Mirror"] = events(doc)

    message = refused(db_conn, tmp_path, doc, "stream 'off_tiktok': field 'Event' has 50 distinct")
    assert "average 4.0 per value; at least 20 are needed" in message


def test_all_unique_values_are_refused_even_below_the_distinct_limit(data_dir, db_conn, tmp_path):
    doc, _ = fake.build_export()
    items = events(doc)[:90]
    for i, record in enumerate(items):
        record["Event"] = f"EVENT_UNIQUE_{i}"
    fake.sections(doc)["Off TikTok Activity"]["OffTikTokActivityDataList"] = items
    fake.sections(doc)["Activity"]["Mirror"] = items

    refused(db_conn, tmp_path, doc, "90 distinct values over 90 records")


def test_more_distinct_values_than_the_mapping_allows_are_refused(data_dir, db_conn, tmp_path):
    doc, _ = fake.build_export()
    items = events(doc)
    for i, record in enumerate(items):
        record["Event"] = f"EVENT_N{i % 101}"  # 101 names, each repeated about 13 times
    fake.sections(doc)["Activity"]["Mirror"] = items

    refused(db_conn, tmp_path, doc, "101 distinct values \\(the mapping allows 100\\)")


def test_a_small_category_set_may_repeat_few_times(data_dir, db_conn, tmp_path):
    doc, _ = fake.build_export()
    items = events(doc)[:20]
    for i, record in enumerate(items):
        record["Event"] = f"EVENT_SMALL_{i % 10}"  # 10 names, 2 each: too small to hide text
    fake.sections(doc)["Off TikTok Activity"]["OffTikTokActivityDataList"] = items
    fake.sections(doc)["Activity"]["Mirror"] = items

    result = import_social(db_conn, write(tmp_path, doc), load_mapping("tiktok"), OFFSET)

    assert {s.name: s.inserted for s in result.streams}["off_tiktok"] == 20


def test_long_or_odd_values_are_still_refused(data_dir, db_conn, tmp_path):
    doc, _ = fake.build_export()
    events(doc)[0]["Event"] = "ZZTEXT " + "x" * 60
    fake.sections(doc)["Activity"]["Mirror"] = events(doc)

    refused(db_conn, tmp_path, doc, "do not look like short category names")


# --- dry run --------------------------------------------------------------------------------------


def test_dry_run_checks_everything_and_writes_nothing(configured, ayin, tmp_path):
    path = write(tmp_path, fake.build_export()[0])
    _, truth = fake.build_export()

    out = ok(ayin("social", "import", path, "--dry-run"))

    assert out.startswith("Dry run, nothing was written: tiktok export")
    assert f"views: {truth.counts['views']:,} found, 0 errors" in out
    assert "imported" not in out
    assert f"sent {truth.dm_sent:,}, received {truth.dm_received:,}" in out
    assert "hours 00-11" in out and "logins vs views: best-matching shift +0 h" in out
    assert "No problems found" in out
    assert sorted(p.name for p in configured.iterdir()) == ["settings.toml"]  # no db, no key


def test_dry_run_then_real_import_works(configured, ayin, tmp_path):
    path = write(tmp_path, fake.build_export()[0])
    ok(ayin("social", "import", path, "--dry-run"))

    out = ok(ayin("social", "import", path))

    assert "imported" in out and (configured / "social_secret.key").exists()


def test_dry_run_lists_all_simultaneous_problems_at_once(configured, ayin, tmp_path):
    doc, _ = fake.build_export()
    sections = fake.sections(doc)
    del sections["Activity"]["Login History"]  # selector: no list
    del sections["Profile Info"]["ProfileMap"]["userName"]  # no user name
    sections["Activity"]["Search"]["SearchList"][0]["Date"] = "ZZTEXT garbage"  # bad record
    shares = sections["Activity"]["Share History"]["ShareHistoryList"]
    for i, record in enumerate(shares):
        record["Method"] = f"ZZTEXT unique {i}"  # enum: free text
    for i, record in enumerate(events(doc)):
        record["Event"] = f"ZZTEXT_{i}"  # enum: too many
    sections["Activity"]["Mirror"] = events(doc)
    path = write(tmp_path, doc)

    code, out, err = ayin("social", "import", path, "--dry-run")

    assert code == 1 and err == ""
    assert "4 problem(s); a real import would be refused:" in out
    assert "stream 'logins': the selector matches no list" in out
    assert "no 'userName' found under 'ProfileMap'" in out
    assert "stream 'shares': field 'Method'" in out
    assert "stream 'off_tiktok': field 'Event'" in out
    assert "stream 'searches', field 'Date': not a recognised time (1 records, first #1)" in out
    assert "ZZTEXT" not in out + err
    assert sorted(p.name for p in configured.iterdir()) == ["settings.toml"]

    # the real import reports the very same problems, and still writes nothing
    code, out, err = ayin("social", "import", path)
    assert code == 1 and err.count("stream '") >= 3 and "nothing was imported" in err
    assert (
        not (configured / "ayin.db").exists()
        or sqlite3.connect(configured / "ayin.db")
        .execute("SELECT COUNT(*) FROM events")
        .fetchone()[0]
        == 0
    )


def test_dry_run_reports_a_missing_local_offset_as_one_more_problem(data_dir, ayin, tmp_path):
    path = write(tmp_path, fake.build_export()[0])

    code, out, _ = ayin("social", "import", path, "--dry-run")

    assert code == 1 and "1 problem(s)" in out and "local_offset is not set" in out
    assert "views:" in out  # everything else was still checked
    assert list(data_dir.iterdir()) == []


@pytest.mark.parametrize("layered", [True, False])
def test_dry_run_with_both_shapes_and_empty_lists(configured, ayin, tmp_path, layered):
    doc, _ = fake.build_export(extra_layer=layered)
    sections = fake.sections(doc)
    sections["Activity"]["Search"]["SearchList"] = []
    sections["Comment"]["Comments"]["CommentsList"] = []

    out = ok(ayin("social", "import", write(tmp_path, doc), "--dry-run"))

    assert "searches: 0 found, 0 errors" in out and "No problems found" in out
    assert "searches:" not in out.split("hours")[0].split("0 errors")[-1]  # no summary row


def test_dry_run_on_a_zip(configured, ayin):
    out = ok(ayin("social", "import", fake_zip(), "--dry-run"))
    assert "No problems found" in out


def fake_zip():
    from pathlib import Path

    return Path(__file__).resolve().parents[1] / "samples" / "social" / "fake_tiktok.zip"


def test_dry_run_calibration_warnings_are_shown(configured, ayin, tmp_path):
    doc, _ = fake.build_export(string_offset_hours=1)

    out = ok(ayin("social", "import", write(tmp_path, doc), "--dry-run"))

    assert "warning: stream 'live_comments': time strings disagree" in out

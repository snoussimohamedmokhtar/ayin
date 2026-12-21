import json
import sqlite3
import zipfile
from dataclasses import replace

import pytest

from ayin.generators import fake_tiktok as fake
from ayin.social import connector
from ayin.social.connector import SocialImportError, import_social, normalize_name
from ayin.social.mapping import load_mapping

OFFSET = "+01:00"


@pytest.fixture
def export(tmp_path):
    doc, truth = fake.build_export()
    path = tmp_path / "export.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path, doc, truth


@pytest.fixture
def imported(data_dir, db_conn, export):
    path, doc, truth = export
    result = import_social(db_conn, path, load_mapping("tiktok"), OFFSET)
    return result, truth


def count(conn, where="1=1", *params):
    return conn.execute(f"SELECT COUNT(*) FROM events WHERE {where}", params).fetchone()[0]


def by_stream(result):
    return {s.name: s for s in result.streams}


def test_every_stream_is_imported_with_the_planted_count(imported, db_conn):
    result, truth = imported

    for name, stream in by_stream(result).items():
        assert stream.found == truth.counts[name], name
        assert stream.inserted == truth.counts[name] and not stream.errors, name
    assert count(db_conn, "source = 'social'") == sum(truth.counts.values())
    assert result.warnings == []


def test_direction_is_detected_case_insensitively(imported, db_conn):
    _, truth = imported

    assert count(db_conn, "type = 'dm_sent'") == truth.dm_sent
    assert count(db_conn, "type = 'dm_received'") == truth.dm_received


def test_name_normalisation():
    assert normalize_name("  ＡLice ") == normalize_name("alice")
    assert normalize_name("ZZUSERself") == normalize_name("zzuserSELF")


def test_nothing_personal_reaches_the_database(imported, db_conn):
    dump = "\n".join(db_conn.iterdump())

    for prefix in fake.MARKER_PREFIXES:
        assert prefix not in dump, prefix
    assert "v.invalid" not in dump and "Chat History" not in dump
    assert "ZZUSER".lower() not in dump.lower()


def test_text_and_text_fields_are_null_and_metadata_is_hashes_only(imported, db_conn):
    assert count(db_conn, "source = 'social' AND text IS NOT NULL") == 0
    row = db_conn.execute("SELECT metadata FROM events WHERE type = 'view' LIMIT 1").fetchone()
    meta = json.loads(row["metadata"])
    assert set(meta) == {"platform", "stream", "content"} and len(meta["content"]) == 32
    dm = json.loads(
        db_conn.execute("SELECT metadata FROM events WHERE type = 'dm_sent' LIMIT 1").fetchone()[0]
    )
    # `partner`: keyed hash of the one other party of a one-to-one conversation
    assert set(dm) == {"platform", "stream", "conversation", "direction", "partner"}
    assert len(dm["partner"]) == 32
    off = json.loads(
        db_conn.execute("SELECT metadata FROM events WHERE type = 'off_tiktok' LIMIT 1").fetchone()[
            0
        ]
    )
    assert set(off) == {"platform", "stream", "source", "enum"}


def test_each_distinct_link_gets_its_own_hash(imported, db_conn):
    hashes = {
        json.loads(r[0])["content"]
        for r in db_conn.execute("SELECT metadata FROM events WHERE type = 'view'")
        if "content" in json.loads(r[0])  # views whose link was empty are kept without one
    }
    assert len(hashes) > 100


def test_posts_keep_likes_as_a_value(imported, db_conn):
    _, truth = imported
    rows = db_conn.execute("SELECT value, unit FROM events WHERE type = 'post'").fetchall()

    assert all(r["unit"] == "count" for r in rows)
    assert sorted(r["value"] for r in rows) == sorted(truth.post_likes)


def test_times_are_stored_as_local_and_utc(data_dir, db_conn, export):
    path, doc, _ = export
    import_social(db_conn, path, load_mapping("tiktok"), OFFSET)
    row = db_conn.execute(
        "SELECT ts, tz_offset, ts_utc, ts_precision FROM events WHERE type = 'login'"
        " ORDER BY ts_utc LIMIT 1"
    ).fetchone()
    first = min(
        r["Date"] for r in fake.sections(doc)["Activity"]["Login History"]["LoginHistoryList"]
    )

    assert row["ts_utc"] == first.replace(" ", "T") + "Z"
    assert row["tz_offset"] == OFFSET and row["ts_precision"] == "second"
    local = int(row["ts"][11:13])
    assert local == (int(first[11:13]) + 1) % 24


def test_utc_suffixed_strings_ignore_the_assumed_zone(data_dir, db_conn, export):
    path, doc, _ = export
    mapping = replace(load_mapping("tiktok"), assume_zone="+05:00")
    import_social(db_conn, path, mapping, OFFSET)
    sample = fake.sections(doc)["Comment"]["Comments"]["CommentsList"][0]["date"]
    stored = db_conn.execute(
        "SELECT ts_utc FROM events WHERE type = 'comment' AND dedup_key LIKE ?",
        (f"%|{sample}|%",),
    ).fetchone()[0]

    assert stored == sample[:10] + "T" + sample[11:19] + "Z"


# --- idempotence, zone changes, atomicity -------------------------------------------------------


def test_reimport_is_a_noop_and_zip_of_the_same_export_too(imported, db_conn, export, tmp_path):
    path, _, truth = export
    before = count(db_conn)
    again = import_social(db_conn, path, load_mapping("tiktok"), OFFSET)

    assert count(db_conn) == before
    assert all(s.inserted == 0 and s.updated == 0 for s in again.streams)
    assert sum(s.unchanged for s in again.streams) == sum(truth.counts.values())

    archive = tmp_path / "export.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.write(path, "data.json")
    zipped = import_social(db_conn, archive, load_mapping("tiktok"), OFFSET)
    assert count(db_conn) == before and sum(s.inserted for s in zipped.streams) == 0


def test_exact_duplicate_records_are_kept_by_the_occurrence_counter(imported, db_conn):
    result, truth = imported

    assert by_stream(result)["views"].inserted == truth.counts["views"]
    keys = [r[0] for r in db_conn.execute("SELECT dedup_key FROM events WHERE type = 'view'")]
    assert sum(k.endswith("|2") for k in keys) == truth.duplicate_views


def snapshot(conn, type_):
    return {
        r["dedup_key"]: (r["ts"], r["tz_offset"], r["ts_utc"])
        for r in conn.execute(
            "SELECT dedup_key, ts, tz_offset, ts_utc FROM events WHERE type = ?", (type_,)
        )
    }


def test_wrong_zone_then_fixed_updates_times_without_duplicating(data_dir, db_conn, export):
    path, _, truth = export
    wrong = replace(load_mapping("tiktok"), assume_zone="+01:00")
    import_social(db_conn, path, wrong, OFFSET)
    total, views_before = count(db_conn), snapshot(db_conn, "view")
    comments_before = snapshot(db_conn, "comment")

    fixed = import_social(db_conn, path, load_mapping("tiktok"), OFFSET)

    assert count(db_conn) == total
    views_after = snapshot(db_conn, "view")
    assert views_after.keys() == views_before.keys()
    assert all(views_after[k][2] != views_before[k][2] for k in views_after)  # ts_utc shifted
    one_hour = {
        (int(views_after[k][2][11:13]) - int(views_before[k][2][11:13])) % 24 for k in views_after
    }
    assert one_hour == {1}
    assert snapshot(db_conn, "comment") == comments_before  # " UTC" strings never move
    assert by_stream(fixed)["views"].updated == truth.counts["views"]
    assert by_stream(fixed)["views"].inserted == 0
    assert by_stream(fixed)["comments"].unchanged == truth.counts["comments"]


def test_changing_local_offset_updates_local_times_only(data_dir, db_conn, export):
    path, _, _ = export
    mapping = load_mapping("tiktok")
    import_social(db_conn, path, mapping, "+00:00")
    before = snapshot(db_conn, "login")

    import_social(db_conn, path, mapping, "+01:00")
    after = snapshot(db_conn, "login")

    assert before.keys() == after.keys()
    assert all(before[k][2] == after[k][2] and before[k][1] != after[k][1] for k in after)
    assert all(before[k][0] != after[k][0] for k in after)


def test_a_failure_leaves_no_partial_import(data_dir, db_conn, export, monkeypatch):
    path, _, _ = export
    original = connector._upsert_stream
    calls = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 3:
            raise sqlite3.OperationalError("disk full")
        return original(*args, **kwargs)

    monkeypatch.setattr(connector, "_upsert_stream", flaky)
    with pytest.raises(sqlite3.OperationalError):
        import_social(db_conn, path, load_mapping("tiktok"), OFFSET)

    assert count(db_conn) == 0
    assert db_conn.execute("SELECT COUNT(*) FROM import_batches").fetchone()[0] == 0
    assert db_conn.execute("SELECT COUNT(*) FROM app_meta").fetchone()[0] == 0


# --- selectors and enums ----------------------------------------------------------------------


def test_the_videolist_ambiguity_is_an_error_naming_the_stream(data_dir, db_conn, export):
    path, _, _ = export
    mapping = load_mapping("tiktok")
    ambiguous = tuple(
        replace(s, select=replace(s.select, not_under=())) if s.name == "views" else s
        for s in mapping.streams
    )

    with pytest.raises(SocialImportError, match="stream 'views'.*2 different lists"):
        import_social(db_conn, path, replace(mapping, streams=ambiguous), OFFSET)
    assert count(db_conn) == 0


def test_identical_copies_are_used_once_and_reported(data_dir, db_conn, export):
    path, _, truth = export
    mapping = load_mapping("tiktok")
    loose = tuple(
        replace(s, select=replace(s.select, under=())) if s.name == "off_tiktok" else s
        for s in mapping.streams
    )

    result = import_social(db_conn, path, replace(mapping, streams=loose), OFFSET)

    assert by_stream(result)["off_tiktok"].copies == 2
    assert by_stream(result)["off_tiktok"].inserted == truth.counts["off_tiktok"]
    assert any("2 identical copies" in note for note in result.notes)


def test_an_enum_with_too_many_values_refuses_the_whole_import(data_dir, db_conn, tmp_path):
    doc, _ = fake.build_export()
    items = fake.sections(doc)["Activity"]["Share History"]["ShareHistoryList"]
    for i, item in enumerate(items):
        item["Method"] = f"ZZTEXT free text number {i}"
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(doc))
    mapping = load_mapping("tiktok")
    tight = tuple(
        replace(s, enums=(("SharedContent", 20), ("Method", 3))) if s.name == "shares" else s
        for s in mapping.streams
    )

    with pytest.raises(SocialImportError, match="stream 'shares'.*'Method'.*free text") as exc:
        import_social(db_conn, path, replace(mapping, streams=tight), OFFSET)
    assert "ZZTEXT" not in str(exc.value)
    assert count(db_conn) == 0


def test_enum_values_that_look_like_sentences_are_refused(data_dir, db_conn, tmp_path):
    doc, _ = fake.build_export()
    fake.sections(doc)["Activity"]["Share History"]["ShareHistoryList"][0]["Method"] = "x" * 80
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(doc))

    with pytest.raises(SocialImportError, match="do not look like short category names"):
        import_social(db_conn, path, load_mapping("tiktok"), OFFSET)
    assert count(db_conn) == 0


def test_excluded_sections_are_never_read(imported, db_conn):
    # the Settings section holds a decoy VideoList; it must not have been picked up
    assert count(db_conn, "type = 'view' AND dedup_key LIKE '%2000-01-01%'") == 0


# --- bad records and the profile ----------------------------------------------------------------


def test_bad_records_are_reported_by_stream_index_and_field_only(data_dir, db_conn, tmp_path):
    doc, truth = fake.build_export()
    views = fake.sections(doc)["Activity"]["Video Browsing History"]["VideoList"]
    views[0]["Date"] = "ZZTEXT not a time"
    del views[1]["Date"]
    views[2] = "ZZTEXT not an object"
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(doc))

    result = import_social(db_conn, path, load_mapping("tiktok"), OFFSET)

    stream = by_stream(result)["views"]
    assert stream.inserted == truth.counts["views"] - 3 and len(stream.errors) == 3
    messages = {e.index: e.message for e in stream.errors}
    assert messages[1] == "field 'Date': not a recognised time"
    assert messages[2] == "field 'Date': missing"
    assert messages[3] == "record: not an object"
    assert "ZZTEXT" not in "".join(messages.values())


def test_missing_profile_name_refuses_the_import(data_dir, db_conn, tmp_path):
    doc, _ = fake.build_export()
    del fake.sections(doc)["Profile Info"]
    path = tmp_path / "x.json"
    path.write_text(json.dumps(doc))

    with pytest.raises(SocialImportError, match="user name could not be found"):
        import_social(db_conn, path, load_mapping("tiktok"), OFFSET)
    assert count(db_conn) == 0


def test_a_user_name_that_matches_nothing_warns(data_dir, db_conn, tmp_path):
    doc, _ = fake.build_export()
    fake.sections(doc)["Profile Info"]["ProfileMap"]["userName"] = "somebody else"
    path = tmp_path / "x.json"
    path.write_text(json.dumps(doc))

    result = import_social(db_conn, path, load_mapping("tiktok"), OFFSET)

    assert any("no sent messages found" in w for w in result.warnings)
    assert count(db_conn, "type = 'dm_sent'") == 0


def test_a_missing_list_names_the_stream(data_dir, db_conn, tmp_path):
    doc, _ = fake.build_export()
    del fake.sections(doc)["Activity"]["Login History"]
    path = tmp_path / "x.json"
    path.write_text(json.dumps(doc))

    with pytest.raises(SocialImportError, match="stream 'logins'.*no list"):
        import_social(db_conn, path, load_mapping("tiktok"), OFFSET)


def test_not_json_is_refused_without_content(data_dir, db_conn, tmp_path):
    path = tmp_path / "x.json"
    path.write_text("ZZTEXT not json {")

    with pytest.raises(SocialImportError) as exc:
        import_social(db_conn, path, load_mapping("tiktok"), OFFSET)
    assert "ZZTEXT" not in str(exc.value)


def test_missing_secret_with_data_refuses_and_changes_nothing(imported, db_conn, export, data_dir):
    path, _, _ = export
    (data_dir / "social_secret.key").unlink()
    before = count(db_conn)

    with pytest.raises(SocialImportError, match="Restore social_secret.key"):
        import_social(db_conn, path, load_mapping("tiktok"), OFFSET)
    assert count(db_conn) == before and not (data_dir / "social_secret.key").exists()


def test_social_events_do_not_touch_bank_or_system_analysis(imported, db_conn):
    from ayin.analysis.data import load_transactions
    from ayin.analysis.system.data import load_system_events

    assert load_transactions(db_conn) == [] and load_system_events(db_conn) == []

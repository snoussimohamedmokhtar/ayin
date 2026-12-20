"""Exporting and importing insight statuses and notes."""

import json
from datetime import date, datetime

import pytest
from cli_helpers import PROFILE, YEAR, ids, ok

from ayin.analysis.findings import FINGERPRINT_VERSION
from ayin.analysis.pipeline import analyze
from ayin.config import DATA_DIR_ENV, repo_root
from ayin.insights.store import (
    InsightError,
    export_reviews,
    import_reviews,
    list_insights,
    save_run,
    set_status,
)

AS_OF = date(2026, 12, 31)
NOW = datetime(2027, 1, 5, 9, 0, 0)
LATER = datetime(2027, 2, 1, 9, 0, 0)


@pytest.fixture
def stored(db_conn, year_txns):
    save_run(db_conn, analyze(year_txns, as_of=AS_OF), year_txns, as_of=AS_OF, now=NOW)
    return db_conn


def _by_type(conn, kind):
    return next(i for i in list_insights(conn) if i.type == kind)


# --- store level ---------------------------------------------------------------------


def test_export_is_keyed_by_fingerprint_with_status_and_note_only(stored):
    anomaly = _by_type(stored, "anomaly")
    price = _by_type(stored, "price_change")
    set_status(stored, anomaly.short_id, "dismissed", "bought a sofa", now=NOW)
    set_status(stored, price.short_id, "accepted", now=NOW)

    data = export_reviews(stored)

    assert data["format"] == 2 and data["fingerprint_version"] == FINGERPRINT_VERSION
    assert data["insights"] == {
        anomaly.fingerprint: {"status": "dismissed", "note": "bought a sofa"},
        price.fingerprint: {"status": "accepted", "note": None},
    }  # the dozens of untouched 'new' insights are not exported


def test_a_note_alone_on_a_new_insight_is_exported(stored):
    anomaly = _by_type(stored, "anomaly")
    set_status(stored, anomaly.short_id, "new", "look at this later", now=NOW)

    assert export_reviews(stored)["insights"] == {
        anomaly.fingerprint: {"status": "new", "note": "look at this later"}
    }


def test_older_run_insights_are_exported_too(stored, year_txns):
    anomaly = _by_type(stored, "anomaly")
    set_status(stored, anomaly.short_id, "dismissed", now=NOW)
    save_run(stored, [], year_txns, as_of=AS_OF, now=LATER)  # the anomaly is no longer current

    assert list(export_reviews(stored)["insights"]) == [anomaly.fingerprint]


def test_round_trip_into_a_rebuilt_database(stored, tmp_path, year_txns):
    from ayin.db import get_connection, init_schema

    anomaly = _by_type(stored, "anomaly")
    price = _by_type(stored, "price_change")
    set_status(stored, anomaly.short_id, "dismissed", "bought a sofa", now=NOW)
    set_status(stored, price.short_id, "accepted", "known rise", now=NOW)
    exported = json.loads(json.dumps(export_reviews(stored)))  # through real JSON

    fresh = get_connection(str(tmp_path / "fresh.db"))
    init_schema(fresh)
    save_run(fresh, analyze(year_txns, as_of=AS_OF), year_txns, as_of=AS_OF, now=LATER)
    result = import_reviews(fresh, exported, now=LATER)

    assert (result.applied, result.unchanged, result.unknown) == (2, 0, 0)
    assert export_reviews(fresh) == export_reviews(stored)
    assert _by_type(fresh, "anomaly").status == "dismissed"
    assert _by_type(fresh, "price_change").note == "known rise"
    assert import_reviews(fresh, exported, now=LATER).unchanged == 2  # importing twice is a no-op
    fresh.close()


def test_import_before_analyze_reports_unknown_and_changes_nothing(stored, tmp_path):
    from ayin.db import get_connection, init_schema

    anomaly = _by_type(stored, "anomaly")
    set_status(stored, anomaly.short_id, "dismissed", now=NOW)
    empty = get_connection(str(tmp_path / "empty.db"))
    init_schema(empty)

    result = import_reviews(empty, export_reviews(stored), now=LATER)

    assert (result.applied, result.unchanged, result.unknown) == (0, 0, 1)
    empty.close()


def test_the_file_wins_over_the_database(stored):
    anomaly = _by_type(stored, "anomaly")
    set_status(stored, anomaly.short_id, "accepted", "mine", now=NOW)
    data = {
        "format": 1,
        "fingerprint_version": FINGERPRINT_VERSION,
        "insights": {anomaly.fingerprint: {"status": "dismissed", "note": None}},
    }

    result = import_reviews(stored, data, now=LATER)

    assert result.applied == 1
    after = _by_type(stored, "anomaly")
    assert (after.status, after.note) == ("dismissed", None)
    assert after.updated_at == "2027-02-01T09:00:00"


def _data(insights, **overrides):
    header = {"format": 1, "fingerprint_version": FINGERPRINT_VERSION}
    return {**header, "insights": insights, **overrides}


GOOD_KEY = "a" * 64


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ([], "Not an Ayin review export"),
        ({"insights": {}}, "Unsupported review export format"),
        (_data({}, format=3), "Unsupported review export format"),
        (_data({}, fingerprint_version=99), "different fingerprint version"),
        (_data({"abc": {"status": "new", "note": None}}), "not a fingerprint"),
        (_data({GOOD_KEY: {"status": "maybe", "note": None}}), "status must be one of"),
        (_data({GOOD_KEY: {"status": "new", "note": 5}}), "note must be text"),
        (_data({GOOD_KEY: {"status": "new", "extra": 1}}), "only 'status' and 'note'"),
        (_data({GOOD_KEY: "dismissed"}), "only 'status' and 'note'"),
    ],
)
def test_invalid_files_are_rejected(stored, data, message):
    with pytest.raises(InsightError, match=message):
        import_reviews(stored, data, now=LATER)


def test_a_bad_entry_changes_nothing_not_even_the_good_ones(stored):
    anomaly = _by_type(stored, "anomaly")
    data = _data(
        {
            anomaly.fingerprint: {"status": "dismissed", "note": None},
            "b" * 64: {"status": "bogus", "note": None},
        }
    )

    with pytest.raises(InsightError):
        import_reviews(stored, data, now=LATER)

    assert _by_type(stored, "anomaly").status == "new"


def test_error_messages_do_not_quote_the_notes_or_values(stored):
    data = _data({GOOD_KEY: {"status": "new", "note": 12345}, "c" * 64: {"status": "SECRET"}})

    with pytest.raises(InsightError) as caught:
        import_reviews(stored, data, now=LATER)

    assert "12345" not in str(caught.value) and "SECRET" not in str(caught.value)


# --- CLI level -------------------------------------------------------------------------


def _analysed(ayin, directory, files, monkeypatch):
    monkeypatch.setenv(DATA_DIR_ENV, str(directory))
    ok(ayin("import", *files, *PROFILE))
    ok(ayin("link"))
    ok(ayin("analyze"))


def test_cli_round_trip_across_a_deleted_database(tmp_path, monkeypatch, ayin):
    first = tmp_path / "first"
    first.mkdir()
    _analysed(ayin, first, YEAR, monkeypatch)
    found = ids(ok(ayin("insights", "list")))
    ok(ayin("insights", "dismiss", found["anomaly"], "--note", "bought a sofa"))
    ok(ayin("insights", "accept", found["price_change"]))
    backup = tmp_path / "reviews.json"

    assert "Exported 2 reviewed insights" in ok(ayin("insights", "export", backup))

    second = tmp_path / "second"  # the first database is "deleted": a fresh one is built
    second.mkdir()
    _analysed(ayin, second, list(reversed(YEAR)), monkeypatch)
    assert found["anomaly"] in ok(ayin("insights", "list"))  # new again, nothing remembered
    out = ok(ayin("insights", "import", backup))

    assert "2 updated, 0 unchanged, 0 not in this database." in out
    assert found["anomaly"] not in ok(ayin("insights", "list"))
    dismissed = ok(ayin("insights", "list", "--status", "dismissed"))
    assert found["anomaly"] in dismissed and "bought a sofa" in dismissed
    assert "accepted" in ok(ayin("insights", "list", "--type", "price_change"))
    assert "0 updated, 2 unchanged" in ok(ayin("insights", "import", backup))


def test_cli_import_before_analyze_says_what_to_do(tmp_path, monkeypatch, ayin, data_dir):
    backup = tmp_path / "reviews.json"
    backup.write_text(json.dumps(_data({GOOD_KEY: {"status": "dismissed", "note": None}})))

    out = ok(ayin("insights", "import", backup))

    assert "0 updated, 0 unchanged, 1 not in this database." in out
    assert "Run `ayin analyze` first" in out


def test_cli_export_file_is_readable_json_keyed_by_fingerprint(tmp_path, monkeypatch, ayin):
    first = tmp_path / "d"
    first.mkdir()
    _analysed(ayin, first, YEAR, monkeypatch)
    anomaly_id = ids(ok(ayin("insights", "list")))["anomaly"]
    ok(ayin("insights", "dismiss", anomaly_id, "--note", "café"))
    backup = tmp_path / "reviews.json"

    ok(ayin("insights", "export", backup))

    text = backup.read_text(encoding="utf-8")
    assert "café" in text  # real characters, not \u escapes
    (fingerprint,) = json.loads(text)["insights"]
    assert fingerprint.startswith(anomaly_id)


def test_cli_export_does_not_overwrite_without_force(tmp_path, monkeypatch, ayin, data_dir):
    target = tmp_path / "reviews.json"
    target.write_text("keep me")

    code, _, err = ayin("insights", "export", target)
    assert code == 1 and "--force" in err and target.read_text() == "keep me"

    assert ayin("insights", "export", target, "--force")[0] == 0
    assert json.loads(target.read_text())["format"] == 2


def test_cli_export_refuses_to_write_inside_the_repo(ayin, data_dir):
    target = repo_root() / "samples" / "reviews.json"

    code, _, err = ayin("insights", "export", target)

    assert code == 2 and "source repo" in err
    assert not target.exists()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("{not json", "not valid JSON"),
        ('{"format": 1}', "Not an Ayin review export"),
        (b"\xff\xfe\x00", "Cannot read"),
    ],
)
def test_cli_import_errors_exit_1(ayin, data_dir, tmp_path, content, message):
    bad = tmp_path / "bad.json"
    bad.write_bytes(content if isinstance(content, bytes) else content.encode())

    code, _, err = ayin("insights", "import", bad)

    assert code == 1 and message in err


def test_cli_import_of_a_missing_file(ayin, data_dir, tmp_path):
    code, _, err = ayin("insights", "import", tmp_path / "nope.json")

    assert code == 1 and "Cannot read" in err

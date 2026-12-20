"""Check-ins in the insight export/import file."""

import json
from datetime import date, datetime

import pytest
from cli_helpers import ok

from ayin.analysis.findings import FINGERPRINT_VERSION
from ayin.checkins import load_checkins, save_checkin
from ayin.config import repo_root
from ayin.db import get_connection
from ayin.insights.store import InsightError, export_reviews, import_reviews

NOW = datetime(2026, 11, 20, 21, 30)
LATER = datetime(2027, 2, 1, 9, 0)


def file_data(checkins, **overrides):
    return {
        "format": 2,
        "fingerprint_version": FINGERPRINT_VERSION,
        "insights": {},
        "checkins": checkins,
        **overrides,
    }


def rows(conn):
    return [(c.day.isoformat(), c.mood, c.energy) for c in load_checkins(conn)]


def test_export_lists_every_checkin_by_date(db_conn):
    save_checkin(db_conn, date(2026, 11, 3), 4, 2, now=NOW)
    save_checkin(db_conn, date(2026, 11, 1), 1, 5, now=NOW)

    data = export_reviews(db_conn)

    assert data["format"] == 2
    assert data["checkins"] == {
        "2026-11-01": {"mood": 1, "energy": 5},
        "2026-11-03": {"mood": 4, "energy": 2},
    }


def test_round_trip_into_an_empty_database(db_conn, tmp_path):
    save_checkin(db_conn, date(2026, 11, 3), 4, 2, now=NOW)
    save_checkin(db_conn, date(2026, 11, 4), 3, 3, now=NOW)
    fresh = get_connection(str(tmp_path / "other.db"))
    from ayin.db import init_schema

    init_schema(fresh)

    result = import_reviews(fresh, export_reviews(db_conn), now=LATER)

    assert rows(fresh) == rows(db_conn)
    assert (result.checkins_applied, result.checkins_unchanged, result.has_checkins) == (
        2,
        0,
        True,
    )
    assert import_reviews(fresh, export_reviews(db_conn), now=LATER).checkins_unchanged == 2
    fresh.close()


def test_the_file_wins_and_keeps_the_original_creation_time(db_conn):
    save_checkin(db_conn, date(2026, 11, 3), 4, 2, now=NOW)
    save_checkin(db_conn, date(2026, 11, 5), 2, 2, now=NOW)

    result = import_reviews(
        db_conn,
        file_data({"2026-11-03": {"mood": 1, "energy": 1}, "2026-11-04": {"mood": 5, "energy": 5}}),
        now=LATER,
    )

    assert rows(db_conn) == [
        ("2026-11-03", 1, 1),
        ("2026-11-04", 5, 5),
        ("2026-11-05", 2, 2),
    ]  # the file wins where it speaks; other dates stay
    assert result.checkins_applied == 2
    created = dict(db_conn.execute("SELECT date, created_at FROM checkins").fetchall())
    assert created["2026-11-03"] == "2026-11-20T21:30:00"
    assert created["2026-11-04"] == "2027-02-01T09:00:00"


def test_a_version_one_file_still_imports_and_touches_no_checkins(db_conn):
    save_checkin(db_conn, date(2026, 11, 3), 4, 2, now=NOW)
    old = {"format": 1, "fingerprint_version": FINGERPRINT_VERSION, "insights": {}}

    result = import_reviews(db_conn, old, now=LATER)

    assert rows(db_conn) == [("2026-11-03", 4, 2)] and result.has_checkins is False


def test_a_version_one_file_cannot_carry_checkins(db_conn):
    with pytest.raises(InsightError, match="check-ins section"):
        import_reviews(db_conn, file_data({}, format=1), now=LATER)


@pytest.mark.parametrize(
    "checkins",
    [
        {"2026-11-03": {"mood": 6, "energy": 3}},
        {"2026-11-03": {"mood": 0, "energy": 3}},
        {"2026-11-03": {"mood": "3", "energy": 3}},
        {"2026-11-03": {"mood": True, "energy": 3}},
        {"2026-11-03": {"mood": 3.0, "energy": 3}},
        {"2026-11-03": {"mood": 3}},
        {"2026-11-03": {"mood": 3, "energy": 3, "note": "x"}},
        {"2026-11-03": 4},
        {"11/03/2026": {"mood": 3, "energy": 3}},
        {"2026-13-45": {"mood": 3, "energy": 3}},
        [],
    ],
)
def test_bad_checkins_are_rejected_whole_and_never_quoted(db_conn, checkins):
    save_checkin(db_conn, date(2026, 11, 1), 3, 3, now=NOW)
    data = file_data(
        {"2026-11-02": {"mood": 4, "energy": 4}, **checkins}
        if isinstance(checkins, dict)
        else checkins
    )

    with pytest.raises(InsightError) as caught:
        import_reviews(db_conn, data, now=LATER)

    assert rows(db_conn) == [("2026-11-01", 3, 3)]  # nothing was applied
    message = str(caught.value)
    assert "check-in" in message
    for forbidden in ("SECRET", "11/03/2026", "2026-13-45"):
        assert forbidden not in message


def test_export_and_import_through_the_cli(tmp_path, ayin, data_dir):
    ok(ayin("checkin", "--mood", "4", "--energy", "2", "--date", "2026-11-03"))
    ok(ayin("checkin", "--mood", "1", "--energy", "5", "--date", "2026-11-04"))
    backup = tmp_path / "reviews.json"

    assert "and 2 check-ins" in ok(ayin("insights", "export", backup))
    assert json.loads(backup.read_text())["checkins"]["2026-11-04"] == {"mood": 1, "energy": 5}

    ok(ayin("checkin", "--mood", "3", "--energy", "3", "--date", "2026-11-03"))
    out = ok(ayin("insights", "import", backup))

    assert "Check-ins: 1 added or updated, 1 unchanged." in out
    assert "Saved check-in for 2026-11-03: 2 check-ins" in ok(
        ayin("checkin", "--mood", "4", "--energy", "2", "--date", "2026-11-03")
    )


def test_no_checkins_means_no_extra_words_in_the_export_message(tmp_path, ayin, data_dir):
    out = ok(ayin("insights", "export", tmp_path / "r.json"))

    assert "check-ins" not in out


def test_export_with_checkins_refuses_to_write_inside_the_repo(ayin, data_dir):
    ok(ayin("checkin", "--mood", "4", "--energy", "2", "--date", "2026-11-03"))
    target = repo_root() / "samples" / "reviews.json"

    code, out, err = ayin("insights", "export", target)

    assert code == 2 and "source repo" in err and not target.exists()
    assert "2026-11-03" not in out + err

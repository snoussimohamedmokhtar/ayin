import json
from dataclasses import replace

from ayin.generators import fake_tiktok as fake
from ayin.social import calibrate
from ayin.social.connector import import_social
from ayin.social.mapping import load_mapping

OFFSET = "+01:00"


def run(db_conn, tmp_path, mapping=None, **export_args):
    doc, _ = fake.build_export(**export_args)
    path = tmp_path / "e.json"
    path.write_text(json.dumps(doc))
    return import_social(db_conn, path, mapping or load_mapping("tiktok"), OFFSET)


def test_consistent_export_reports_zero_offsets_and_no_warnings(data_dir, db_conn, tmp_path):
    result = run(db_conn, tmp_path)

    notes = "\n".join(result.notes)
    assert "string minus epoch: median +0 min (min +0, max +0)" in notes
    assert "logins vs views: best-matching shift +0 h" in notes
    assert result.warnings == []


def test_local_time_strings_trigger_a_warning_that_names_the_right_zone(
    data_dir, db_conn, tmp_path
):
    result = run(db_conn, tmp_path, string_offset_hours=1)  # strings are really +01:00

    warning = next(w for w in result.warnings if "live_comments" in w)
    assert "+60 min" in warning and "look like +01:00 time" in warning
    assert "nothing was changed" in warning


def test_the_calibration_agrees_when_the_mapping_zone_is_right(data_dir, db_conn, tmp_path):
    mapping = replace(load_mapping("tiktok"), assume_zone="+01:00")

    result = run(db_conn, tmp_path, mapping, string_offset_hours=1)

    assert [w for w in result.warnings if "live_comments" in w] == []
    assert any("median +0 min" in n for n in result.notes)


def test_shifted_logins_are_reported_as_an_hour_shift(data_dir, db_conn, tmp_path):
    result = run(db_conn, tmp_path, login_shift_hours=1)

    assert any("logins vs views: best-matching shift +1 h" in n for n in result.notes)
    assert any("logins look +1 h later than views" in w for w in result.warnings)


def test_calibration_never_changes_stored_times(data_dir, db_conn, tmp_path):
    run(db_conn, tmp_path, string_offset_hours=1)
    stored = db_conn.execute(
        "SELECT ts_utc FROM events WHERE type = 'live_comment' ORDER BY ts_utc LIMIT 1"
    ).fetchone()[0]
    doc, _ = fake.build_export(string_offset_hours=1)
    first = min(
        c["CommentTime"]
        for room in fake.sections(doc)["Live"]["WatchLiveMap"].values()
        for c in room["Comments"]
    )

    assert stored == first.replace(" ", "T") + "Z"  # strings still read as UTC


def test_epoch_values_are_not_stored(data_dir, db_conn, tmp_path):
    run(db_conn, tmp_path)
    dump = "\n".join(db_conn.iterdump())

    assert "RawTime" not in dump


def test_not_enough_data_for_the_histogram_check():
    line, warning = calibrate.histogram_lines("views", [1] * 24, "logins", [1] * 24)

    assert "not enough data" in line and warning is None


def test_best_shift_is_circular_and_prefers_zero_on_ties():
    base = [0] * 24
    base[23], base[0] = 100, 100
    moved = base[-1:] + base[:-1]  # everything one hour later

    assert calibrate.best_shift(base, base) == 0
    assert calibrate.best_shift(base, moved) == 1
    flat = [10] * 24
    assert calibrate.best_shift(flat, flat) == 0


def test_epoch_lines_without_a_clean_zone_just_report_the_number():
    check = calibrate.EpochCheck(pairs=3, median=7, low=7, high=7)

    _, warning = calibrate.epoch_lines("s", check, 0)

    assert "+7 min" in warning and "look like" not in warning

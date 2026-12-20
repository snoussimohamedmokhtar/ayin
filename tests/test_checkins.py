"""Check-ins: storage, the `ayin checkin` command, and the privacy of the values."""

import sqlite3
from datetime import date, datetime

import pytest
from cli_helpers import SAMPLES, ok

from ayin.checkins import (
    CheckinError,
    count_checkins,
    effective_date,
    load_checkins,
    save_checkin,
)
from ayin.cli import _paired_days_text
from ayin.db import get_connection

NOW = datetime(2026, 11, 20, 21, 30)
JSON_SAMPLE = SAMPLES / "social" / "fake_tiktok.json"


# --- storage --------------------------------------------------------------------------


def test_one_row_per_date_and_reentering_updates_it(db_conn):
    save_checkin(db_conn, date(2026, 11, 20), 3, 4, now=NOW)
    save_checkin(db_conn, date(2026, 11, 20), 2, 5, now=datetime(2026, 11, 21, 8, 0))

    (row,) = load_checkins(db_conn)
    assert (row.day, row.mood, row.energy) == (date(2026, 11, 20), 2, 5)
    assert count_checkins(db_conn) == 1
    created = db_conn.execute("SELECT created_at FROM checkins").fetchone()[0]
    assert created == "2026-11-20T21:30:00"  # the first entry time is kept


@pytest.mark.parametrize("bad", [0, 6, -1, 3.0, "3", None, True])
def test_scores_outside_one_to_five_are_refused_without_quoting_them(db_conn, bad):
    with pytest.raises(CheckinError) as caught:
        save_checkin(db_conn, date(2026, 11, 20), bad, 3, now=NOW)

    assert str(caught.value) == "Mood and energy must be whole numbers from 1 to 5."
    assert count_checkins(db_conn) == 0


def test_the_database_itself_rejects_out_of_range_scores(db_conn):
    with pytest.raises(sqlite3.IntegrityError):
        db_conn.execute("INSERT INTO checkins VALUES ('2026-11-20', 9, 3, 'x')")


def test_there_is_no_free_text_column(db_conn):
    columns = [r[1] for r in db_conn.execute("PRAGMA table_info(checkins)")]

    assert columns == ["date", "mood", "energy", "created_at"]


@pytest.mark.parametrize(
    ("moment", "counts_for"),
    [
        (datetime(2026, 11, 20, 21, 0), date(2026, 11, 20)),
        (datetime(2026, 11, 21, 4, 59), date(2026, 11, 20)),
        (datetime(2026, 11, 21, 5, 0), date(2026, 11, 21)),
        (datetime(2026, 11, 21, 0, 30), date(2026, 11, 20)),
        (datetime(2026, 3, 1, 1, 0), date(2026, 2, 28)),
    ],
)
def test_before_five_counts_for_the_previous_date(moment, counts_for):
    assert effective_date(moment) == counts_for


# --- the command ----------------------------------------------------------------------


@pytest.fixture
def configured(data_dir):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    return data_dir


def test_flags_save_and_print_only_progress(configured, ayin):
    out = ok(ayin("checkin", "--mood", "4", "--energy", "2", "--date", "2026-11-03"))

    assert out == "Saved check-in for 2026-11-03: 1 check-ins, 0 paired days (42 needed)\n"


def test_the_same_date_again_updates_and_the_count_stays(configured, ayin):
    ok(ayin("checkin", "--mood", "4", "--energy", "2", "--date", "2026-11-03"))
    out = ok(ayin("checkin", "--mood", "1", "--energy", "1", "--date", "2026-11-03"))
    other = ok(ayin("checkin", "--mood", "5", "--energy", "5", "--date", "2026-11-02"))

    assert ": 1 check-ins" in out and ": 2 check-ins" in other


def test_paired_days_count_check_ins_on_days_with_social_data(configured, ayin):
    ok(ayin("social", "import", JSON_SAMPLE))
    ok(ayin("checkin", "--mood", "3", "--energy", "3", "--date", "2026-10-02"))
    ok(ayin("checkin", "--mood", "3", "--energy", "3", "--date", "2026-10-03"))
    out = ok(ayin("checkin", "--mood", "3", "--energy", "3", "--date", "2025-01-01"))

    assert out.endswith(": 3 check-ins, 2 paired days (42 needed)\n")


@pytest.mark.parametrize(
    ("paired", "text"),
    [
        (0, "0 paired days (42 needed)"),
        (41, "41 paired days (42 needed)"),
        (42, "42 paired days"),
        (84, "84 paired days"),
    ],
)
def test_the_target_is_shown_only_until_it_is_reached(paired, text):
    assert _paired_days_text(paired) == text


def test_the_command_drops_the_target_once_enough_days_are_paired(configured, ayin, monkeypatch):
    ok(ayin("social", "import", JSON_SAMPLE))
    monkeypatch.setattr("ayin.cli.PAIRED_DAYS_NEEDED", 2)
    first = ok(ayin("checkin", "--mood", "3", "--energy", "3", "--date", "2026-10-02"))
    second = ok(ayin("checkin", "--mood", "3", "--energy", "3", "--date", "2026-10-03"))

    assert first.endswith(": 1 check-ins, 1 paired days (2 needed)\n")
    assert second.endswith(": 2 check-ins, 2 paired days\n")


def test_questions_are_asked_for_what_is_missing(configured, ayin, monkeypatch):
    answers = iter(["4", "5"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    code, out, _err = ayin("checkin", "--date", "2026-11-03")

    assert code == 0 and "Check-in for 2026-11-03" in out
    assert "Saved check-in for 2026-11-03: 1 check-ins" in out
    (row,) = load_checkins(get_connection(str(configured / "ayin.db")))
    assert (row.mood, row.energy) == (4, 5)


def test_one_flag_given_asks_only_the_other(configured, ayin, monkeypatch):
    asked = []

    def fake_input(prompt=""):
        asked.append(prompt)
        return "3"

    monkeypatch.setattr("builtins.input", fake_input)
    assert ayin("checkin", "--mood", "5", "--date", "2026-11-03")[0] == 0

    assert len(asked) == 1 and asked[0].startswith("Energy")


def test_the_prompt_shows_the_date_it_will_use(configured, ayin, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt="": "3")
    before = effective_date(datetime.now())
    code, out, _ = ayin("checkin")
    after = effective_date(datetime.now())

    assert code == 0
    assert out.splitlines()[0] in {
        f"Check-in for {d.isoformat()} (use --date to choose another day)." for d in (before, after)
    }


def test_wrong_answers_are_not_echoed_and_three_misses_save_nothing(configured, ayin, monkeypatch):
    answers = iter(["777", "abc", "0"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    code, out, err = ayin("checkin", "--date", "2026-11-03")

    assert code == 2 and "nothing was saved" in err
    assert not any(marker in out + err for marker in ("777", "abc"))
    assert count_checkins(get_connection(str(configured / "ayin.db"))) == 0


def test_no_answer_at_all_saves_nothing(configured, ayin, monkeypatch):
    def eof(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    code, _out, err = ayin("checkin", "--date", "2026-11-03")

    assert code == 2 and "nothing was saved" in err


@pytest.mark.parametrize(
    "args", [["--mood", "77"], ["--mood", "xyz"], ["--energy", "0"], ["--mood", "3.5"]]
)
def test_bad_flag_values_are_not_echoed(configured, ayin, args):
    code, out, err = ayin("checkin", *args, "--date", "2026-11-03")
    value = args[1]

    assert code == 2 and "must be a whole number from 1 to 5" in err
    assert value not in out + err.replace("1 to 5", "")


def test_stray_arguments_are_not_echoed(configured, ayin):
    code, out, err = ayin("checkin", "SECRETWORD", "--mood", "3", "--energy", "3")

    assert code == 2 and "SECRETWORD" not in out + err
    assert "unrecognized arguments (not shown)" in err


def test_a_bad_date_and_a_future_date_are_refused(configured, ayin):
    code, _out, err = ayin("checkin", "--mood", "3", "--energy", "3", "--date", "2026-13-45")
    assert code == 2 and "2026-13-45" not in err
    code, _out, err = ayin("checkin", "--mood", "3", "--energy", "3", "--date", "2999-01-01")
    assert code == 2 and "future" in err and "2999" not in err


def test_the_command_needs_the_data_dir(monkeypatch, ayin):
    monkeypatch.delenv("AYIN_DATA_DIR", raising=False)
    code, _out, err = ayin("checkin", "--mood", "3", "--energy", "3")

    assert code == 2 and "AYIN_DATA_DIR" in err

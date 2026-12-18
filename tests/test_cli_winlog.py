"""End-to-end: `ayin winlog import/stats`, link, analyze and report with Windows logs."""

import json

from cli_helpers import PROFILE, SAMPLES, YEAR, ids, ok

from ayin.generators import fake_winlog as fake

WINLOG = [
    SAMPLES / "winlog" / "fake_winlog_part1.jsonl",
    SAMPLES / "winlog" / "fake_winlog_part2.jsonl",
]
MARKER = "ZZSECRETZZ"


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_import_counts_errors_and_reimport(data_dir, ayin):
    out = ok(ayin("winlog", "import", *WINLOG))

    assert "fake_winlog_part1.jsonl: 460 imported, 0 duplicates, 0 errors" in out
    assert "fake_winlog_part2.jsonl: 383 imported, 83 duplicates, 3 errors" in out
    assert "line 234: not valid JSON" in out
    assert "line 235: field 'user': not in the allow-list" in out
    assert "line 236: field 'record_id': missing" in out
    assert "someone" not in out  # the bad record's value is never echoed
    assert "9 crash and hang events linked to applications." in out

    again = ok(ayin("winlog", "import", *WINLOG))
    assert "0 imported, 460 duplicates" in again and "0 imported, 466 duplicates" in again


def test_stats_counts_ranges_and_unmapped_without_messages(data_dir, ayin, tmp_path):
    with_message = tmp_path / "msg.jsonl"
    fields = [*fake.FIELDS, "message"]
    with_message.write_text(
        json.dumps({"format": "ayin-winlog", "version": 1, "fields": fields}) + "\n"
        + json.dumps({"time": "2026-12-01T09:00:00+01:00", "log": "System", "record_id": 1,
                      "provider": "Some-Provider", "event_id": 77, "level": 4, "app": None,
                      "message": f"hello {MARKER}"}) + "\n",
        encoding="utf-8",
    )
    ok(ayin("winlog", "import", *WINLOG, with_message))

    out = ok(ayin("winlog", "stats", "--limit", "3"))

    assert "844 Windows events" in out
    assert "Application: 90 events, 2026-09-07T07:51:00+01:00 .. 2026-11-29T10:04:00+01:00" in out
    assert "System: 754 events, 2026-09-07T07:50:00+01:00 .. 2026-12-01T09:00:00+01:00" in out
    assert "2  unexpected_shutdown" in out
    assert "335  System / Service Control Manager / 7036" in out
    assert "top 3" in out and "Security-SPP" in out and "Some-Provider" not in out  # limit
    assert MARKER not in out


def test_stats_without_data(data_dir, ayin):
    assert "No Windows events yet" in ok(ayin("winlog", "stats"))


def test_winlog_only_flow(data_dir, ayin):
    ok(ayin("winlog", "import", *WINLOG))

    analysed = ok(ayin("analyze"))
    report = ok(ayin("report", "--month", "2026-10"))

    assert "as of 2026-11-29" in analysed
    assert "SYSTEM ACTIVITY IN 2026-10" in report and "SUMMARY" not in report
    assert "photoeditor.exe: 7 crashes on 6 days" in _flat(report)


def test_bank_and_winlog_together(data_dir, ayin):
    ok(ayin("import", *YEAR, *PROFILE))
    ok(ayin("winlog", "import", *WINLOG))
    linked = ok(ayin("link"))

    analysed = ok(ayin("analyze"))
    october = ok(ayin("report", "--month", "2026-10"))
    november = ok(ayin("report", "--month", "2026-11"))

    assert "Windows events: 843 checked, 0 retyped, 9 linked to applications" in linked
    assert "as of 2026-12-31" in analysed
    assert "bank_csv: 2026-01-01..2026-12-31, 464 events, analysed as of 2026-12-31" in analysed
    assert "winlog: 2026-09-07..2026-11-29, 843 events, analysed as of 2026-11-29" in analysed
    assert "SUMMARY 2026-10" in october and "SYSTEM ACTIVITY IN 2026-10" in october
    assert "Sources:\n  bank_csv 2026-01-01..2026-12-31" in october
    flat = _flat(october)
    assert "2 unexpected shutdowns within 3 days: 2026-10-13, 2026-10-15." in flat
    assert "The computer was not used for 7 days, from 2026-09-28 to 2026-10-04." in flat
    assert "Late nights (computer on during 23:00-05:00) are up" in _flat(november)
    # The bank part is what it was without logs.
    assert "Total low +578.268 TND expected +1,440.282 TND high +2,447.847 TND" in _flat(
        ok(ayin("report"))
    )


def test_system_insights_can_be_listed_and_dismissed(data_dir, ayin):
    ok(ayin("winlog", "import", *WINLOG))
    ok(ayin("analyze"))
    crash_id = ids(ok(ayin("insights", "list", "--type", "recurring_crash")))["recurring_crash"]

    ok(ayin("insights", "dismiss", crash_id))
    ok(ayin("analyze"))

    assert "photoeditor" not in ok(ayin("report", "--month", "2026-10"))
    assert crash_id in ok(ayin("insights", "list", "--status", "dismissed"))


def test_link_applies_a_changed_user_mapping(data_dir, ayin):
    ok(ayin("winlog", "import", *WINLOG))
    (data_dir / "winlog_events.toml").write_text(
        '[[event]]\ntype = "boot"\nlog = "System"\nprovider = "EventLog"\nids = [6005]\n',
        encoding="utf-8",
    )

    out = ok(ayin("link"))

    assert "Windows events: 843 checked, 76 retyped" in out
    assert "76  System / EventLog / 6005" not in ok(ayin("winlog", "stats"))


def test_broken_user_mapping_is_a_clear_error(data_dir, ayin):
    (data_dir / "winlog_events.toml").write_text('[[event]]\ntype = "nap"\n', encoding="utf-8")

    code, _, err = ayin("winlog", "import", *WINLOG)

    assert code == 1 and "winlog_events.toml" in err and "field 'log': missing" in err


def test_bad_files_exit_1_without_a_traceback(data_dir, ayin, tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text(f"{MARKER} not a header\n", encoding="utf-8")

    code, out, err = ayin("winlog", "import", bad, tmp_path / "missing.jsonl", WINLOG[0])

    assert code == 1
    assert "bad.jsonl: line 1: the header is not valid JSON" in err
    assert "missing.jsonl: file not found" in err
    assert MARKER not in out + err and "Traceback" not in err
    assert "460 imported" in out  # the good file still imports


def test_winlog_import_respects_the_data_dir_guard(tmp_path, monkeypatch, ayin):
    monkeypatch.delenv("AYIN_DATA_DIR", raising=False)

    code, _, err = ayin("winlog", "import", *WINLOG)

    assert code == 2 and "AYIN_DATA_DIR" in err

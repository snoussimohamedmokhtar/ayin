import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from ayin.connectors.winlog_json import (
    ALLOWED_FIELDS,
    DEFAULT_FIELDS,
    MESSAGE_FIELD,
    WinlogFileError,
    import_winlog,
    scrub_message,
)

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "export_winlog.ps1"
MARKER = "ZZSECRETZZ"  # planted in bad values: must never show up in any error


def header(fields=DEFAULT_FIELDS, **overrides):
    data = {
        "format": "ayin-winlog",
        "version": 1,
        "start": "2026-11-01T00:00:00+01:00",
        "end": "2026-12-01T00:00:00+01:00",
        "fields": list(fields),
        **overrides,
    }
    return json.dumps(data)


def record(**overrides):
    data = {
        "time": "2026-11-03T08:01:02+01:00",
        "log": "System",
        "record_id": 100,
        "provider": "Microsoft-Windows-Kernel-General",
        "event_id": 12,
        "level": 4,
        "app": None,
        **overrides,
    }
    return json.dumps(data, ensure_ascii=False)


def write(tmp_path, lines, name="export.jsonl"):
    path = tmp_path / name
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def rows(conn):
    return conn.execute(
        "SELECT * FROM events WHERE source = 'winlog' ORDER BY ts_utc, id"
    ).fetchall()


# --- happy path ------------------------------------------------------------------


def test_records_become_typed_second_precision_events(db_conn, tmp_path):
    path = write(
        tmp_path,
        [
            header(),
            record(),
            record(record_id=101, time="2026-11-03T12:30:00+01:00",
                   provider="Microsoft-Windows-Kernel-Power", event_id=42),
            record(record_id=7, log="Application", provider="Application Error",
                   event_id=1000, level=2, app="PhotoEditor.exe"),
            record(record_id=102, provider="Service Control Manager", event_id=7036),
        ],
    )

    result = import_winlog(db_conn, path)

    assert (result.inserted, result.duplicates, result.errors) == (4, 0, [])
    events = rows(db_conn)
    assert [e["type"] for e in events] == ["boot", "app_crash", "other", "sleep"]
    boot = events[0]
    assert (boot["ts"], boot["tz_offset"], boot["ts_utc"]) == (
        "2026-11-03T08:01:02", "+01:00", "2026-11-03T07:01:02Z"
    )
    assert boot["ts_precision"] == "second"
    assert boot["dedup_key"] == "System:100:2026-11-03T07:01:02Z"
    assert (boot["source_file"], boot["source_line"]) == ("export.jsonl", 2)
    assert boot["amount_minor"] is None and boot["text"] == "Microsoft-Windows-Kernel-General"
    assert json.loads(boot["metadata"]) == {
        "log": "System", "record_id": 100, "provider": "Microsoft-Windows-Kernel-General",
        "event_id": 12, "level": 4, "app": None,
    }
    crash = next(e for e in events if e["type"] == "app_crash")
    assert json.loads(crash["metadata"])["app"] == "photoeditor.exe"


def test_reimport_is_a_no_op(db_conn, tmp_path):
    path = write(tmp_path, [header(), record(), record(record_id=101)])
    import_winlog(db_conn, path)

    again = import_winlog(db_conn, path)

    assert (again.inserted, again.duplicates) == (0, 2)
    assert len(rows(db_conn)) == 2
    assert db_conn.execute("SELECT COUNT(*) FROM import_batches").fetchone()[0] == 1


def test_overlapping_exports_deduplicate(db_conn, tmp_path):
    first = write(tmp_path, [header(), record(record_id=1), record(record_id=2)], "a.jsonl")
    second = write(tmp_path, [header(), record(record_id=2), record(record_id=3)], "b.jsonl")

    import_winlog(db_conn, first)
    result = import_winlog(db_conn, second)

    assert (result.inserted, result.duplicates) == (1, 1)
    assert len(rows(db_conn)) == 3


def test_a_cleared_log_restarting_record_ids_keeps_every_event(db_conn, tmp_path):
    before = write(tmp_path, [header(), record(record_id=1, time="2026-10-01T09:00:00+01:00")],
                   "before.jsonl")
    after = write(tmp_path, [header(), record(record_id=1, time="2026-11-20T09:00:00+01:00")],
                  "after.jsonl")

    import_winlog(db_conn, before)
    result = import_winlog(db_conn, after)

    assert result.inserted == 1
    assert len(rows(db_conn)) == 2


def test_offsets_and_fractions_are_handled(db_conn, tmp_path):
    path = write(
        tmp_path,
        [
            header(),
            record(record_id=1, time="2026-07-01T23:30:00.1234567+02:00"),
            record(record_id=2, time="2026-11-01T06:00:00Z"),
        ],
    )

    import_winlog(db_conn, path)

    summer, utc = rows(db_conn)
    assert (summer["ts"], summer["tz_offset"], summer["ts_utc"]) == (
        "2026-07-01T23:30:00", "+02:00", "2026-07-01T21:30:00Z"
    )
    assert (utc["tz_offset"], utc["ts_utc"]) == ("+00:00", "2026-11-01T06:00:00Z")


def test_same_record_twice_in_one_file_is_one_event(db_conn, tmp_path):
    result = import_winlog(db_conn, write(tmp_path, [header(), record(), record()]))

    assert (result.inserted, result.duplicates) == (1, 1)


def test_bom_and_blank_lines_are_tolerated(db_conn, tmp_path):
    path = tmp_path / "bom.jsonl"
    path.write_bytes(("\ufeff" + header() + "\n\n" + record() + "\n").encode("utf-8"))

    assert import_winlog(db_conn, path).inserted == 1


def test_app_paths_are_cut_to_the_file_name(db_conn, tmp_path):
    path = write(
        tmp_path,
        [header(), record(log="Application", provider="Application Error", event_id=1000,
                          app=f"C:\\Users\\{MARKER}\\AppData\\Tool.EXE")],
    )

    import_winlog(db_conn, path)

    (event,) = rows(db_conn)
    assert json.loads(event["metadata"])["app"] == "tool.exe"
    assert MARKER not in event["metadata"]


# --- messages ---------------------------------------------------------------------


def test_messages_are_cleaned_on_import_even_if_the_script_did_not(db_conn, tmp_path):
    raw_message = (
        f"User {MARKER}@example.com logged on from 192.168.1.20 (S-1-5-21-111-222-333-1001) "
        f"profile C:\\Users\\{MARKER}\\Documents mac 00:1A:2B:3C:4D:5E share \\\\{MARKER}PC\\d"
        "\nsecond line with more details"
    )
    path = write(
        tmp_path,
        [header(fields=ALLOWED_FIELDS), record(message=raw_message)],
    )

    import_winlog(db_conn, path)

    (event,) = rows(db_conn)
    assert MARKER not in event["text"]
    for placeholder in ("<email>", "<ip>", "<sid>", "C:\\Users\\<user>", "<mac>", "\\\\<host>"):
        assert placeholder in event["text"]
    assert "second line" not in event["text"]
    assert len(event["text"]) <= 160


def test_message_is_cut_to_160_characters():
    assert len(scrub_message("x" * 500)) == 160
    assert scrub_message("   \n  ") is None
    assert scrub_message(None) is None


def test_message_must_be_declared_in_the_header(db_conn, tmp_path):
    path = write(tmp_path, [header(), record(message="hello")])  # default header: no message

    result = import_winlog(db_conn, path)

    assert result.inserted == 0
    assert result.errors[0].message == "field 'message': not declared in the header"


# --- errors -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ("{not json " + MARKER, "not valid JSON"),
        (json.dumps([MARKER]), "not a JSON object"),
        (record(user=MARKER), "field 'user': not in the allow-list"),
        (record(**{f"Weird {MARKER}": 1}), "a field: not in the allow-list"),
        (json.dumps({"time": MARKER}), "field 'log': missing"),
        (record(record_id=None), "field 'record_id': missing"),
        (record(time=MARKER), "field 'time': must be ISO 8601"),
        (record(time="2026-11-03T08:01:02"), "field 'time': must be ISO 8601"),
        (record(time="2026-13-45T08:01:02+01:00"), "field 'time': not a valid date"),
        (record(log=MARKER), "field 'log': must be one of"),
        (record(record_id=MARKER), "field 'record_id'"),
        (record(record_id=-1), "field 'record_id'"),
        (record(record_id=True), "field 'record_id'"),
        (record(provider=""), "field 'provider'"),
        (record(provider=MARKER * 30), "field 'provider'"),
        (record(event_id=70000), "field 'event_id'"),
        (record(level=MARKER), "field 'level'"),
        (record(app=12345), "field 'app'"),
    ],
)
def test_bad_records_are_reported_by_line_and_field_without_their_content(
    db_conn, tmp_path, line, reason
):
    path = write(tmp_path, [header(), record(record_id=1), line, record(record_id=2)])

    result = import_winlog(db_conn, path)

    assert result.inserted == 2  # the good records around it still import
    (error,) = result.errors
    assert error.line == 3
    assert error.message.startswith(reason)
    assert MARKER not in error.message and "12345" not in error.message


@pytest.mark.parametrize(
    ("first_line", "reason"),
    [
        ("garbage " + MARKER, "header is not valid JSON"),
        (json.dumps({"format": "other"}), "not an Ayin winlog export"),
        (header(version=2), "unsupported version"),
        (json.dumps({"format": "ayin-winlog", "version": 1, "fields": "time"}),
         "'fields' must be a list"),
        (header(fields=[*DEFAULT_FIELDS, "user_name"]), "outside the allow-list"),
        (header(fields=["time", "log"]), "does not declare record_id"),
    ],
)
def test_a_bad_header_rejects_the_whole_file(db_conn, tmp_path, first_line, reason):
    path = write(tmp_path, [first_line, record()])

    with pytest.raises(WinlogFileError, match=reason) as caught:
        import_winlog(db_conn, path)

    assert MARKER not in str(caught.value) and "user_name" not in str(caught.value)
    assert rows(db_conn) == []


def test_empty_and_non_utf8_files(db_conn, tmp_path):
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    latin = tmp_path / "latin.jsonl"
    latin.write_bytes(header().encode() + b"\n" + "é".encode("latin-1"))

    with pytest.raises(WinlogFileError, match="empty"):
        import_winlog(db_conn, empty)
    with pytest.raises(WinlogFileError, match="not UTF-8"):
        import_winlog(db_conn, latin)


# --- the export script (never run: it reads real logs) ---------------------------------


def _script() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def test_script_default_fields_match_the_connector_allow_list():
    text = _script()
    fields = re.search(r"^\$Fields = @\(([^)]*)\)", text, re.MULTILINE).group(1)
    extra = re.search(r"if \(\$IncludeMessage\) \{ \$Fields \+= '(\w+)' \}", text).group(1)

    assert tuple(re.findall(r"'(\w+)'", fields)) == DEFAULT_FIELDS
    assert extra == MESSAGE_FIELD


def test_script_message_is_opt_in_and_reads_nothing_personal():
    text = _script()

    assert "[switch]$IncludeMessage" in text
    assert "NoMessage" not in text
    # The message is read in exactly one place, which is only called under -IncludeMessage.
    assert text.count(".Message") == 1
    calls = [line for line in text.splitlines() if "Get-ScrubbedMessage $" in line]
    assert calls and all("if ($IncludeMessage)" in line for line in calls)
    for forbidden in ("MachineName", "UserId", "ContainerLog", "Security"):
        assert forbidden not in text


def test_script_filters_in_the_event_log_service():
    text = _script()

    assert "Get-WinEvent -FilterHashtable $filter" in text
    assert "StartTime = $Start" in text and "EndTime = $End" in text
    assert "Where-Object" not in text and " ? {" not in text


@pytest.mark.skipif(shutil.which("powershell") is None, reason="needs Windows PowerShell")
def test_script_parses_without_running():
    command = (
        "$errors = $null; "
        f"[System.Management.Automation.Language.Parser]::ParseFile('{SCRIPT}', "
        "[ref]$null, [ref]$errors) | Out-Null; "
        "$errors | ForEach-Object { $_.Message }; exit $errors.Count"
    )
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stdout + result.stderr

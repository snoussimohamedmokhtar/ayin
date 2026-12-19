"""`ayin inspect` prints structure only. Marker strings planted in the fake file must never show."""

import json
import zipfile

import pytest
from cli_helpers import ok

from ayin import inspector, jsonpath

# Every one of these appears somewhere in the data (as a value, a key, or part of one).
MARKERS = [
    "ZXQVALUEALPHA",
    "ZXQTITLEWORDS",
    "ZXQURLPATH",
    "ZXQMESSAGE",
    "ZXQFRIEND",
    "ZXQHANDLE",
    "ZXQEMAILUSER",
    "ZXQLANGUAGE",
    "ZXQSECRETKEY",
    "ZXQLONGTEXT",
    "987654321012",
    "424242424242",
    "ZXQIPNOTE",
]


def fake_export() -> dict:
    watch = [
        {
            "Date": f"2024-03-0{1 + i % 5} 22:15:0{i % 10} UTC",
            "Link": f"https://example.invalid/watch/ZXQURLPATH{i}",
            "Title": "ZXQTITLEWORDS and some more words",
            "Owner": "ZXQVALUEALPHA",
        }
        for i in range(12)
    ]
    chat = [
        {
            "Created": "2024-03-01T10:00:00Z",
            "Content": "ZXQMESSAGE " + "ZXQLONGTEXT " * 30,
            "From": "zxqemailuser@example.invalid".replace("zxqemailuser", "ZXQEMAILUSER"),
            "Ip": "10.20.30.40",
        }
        for _ in range(3)
    ]
    return {
        "Activity": {"Watch History": {"Items": watch}},
        "Messages": {
            "Chats": {f"Chat History with ZXQFRIEND{n}": chat for n in range(3)},
            "ByDay": {"2024-03-01": 5, "2024-03-02": 7},
            "Handles": {"@ZXQHANDLE": 1},
            "Ids": {"a1b2c3d4e5f6": [1], "0f9e8d7c6b5a": [2]},
        },
        "Profile": {"Language": "ZXQLANGUAGE", "Secret": "ZXQSECRETKEY", "Note": "ZXQIPNOTE"},
        "Counters": {"Big": 987654321012, "Other": 424242424242, "When": 1710000000, "Rate": 0.5},
        "Empty": [],
        "Flags": {"on": True, "none": None},
    }


@pytest.fixture
def export_file(tmp_path):
    path = tmp_path / "export.json"
    path.write_text(json.dumps(fake_export()), encoding="utf-8")
    return path


def assert_no_markers(*texts: str) -> None:
    for text in texts:
        for marker in MARKERS:
            assert marker not in text, marker
            assert marker.lower() not in text.lower(), marker


# --- no values, no matter what ---------------------------------------------------------------


@pytest.mark.parametrize("extra", [[], ["--hide-keys"]])
def test_markers_never_appear(ayin, export_file, extra):
    code, out, err = ayin("inspect", export_file, *extra)

    assert code == 0, err
    assert_no_markers(out, err)
    assert "Items[].Date" in out or extra  # the structure itself is shown


def test_structure_is_reported(ayin, export_file):
    out = ok(ayin("inspect", export_file))

    assert 'Activity."Watch History".Items[]' in out
    assert "12 records" in out  # a record list, usable as `records`
    line = next(
        x for x in out.splitlines() if x.startswith('Activity."Watch History".Items[].Date')
    )
    assert "datetime YYYY-MM-DD HH:MM:SS UTC" in line and "medium" in line
    assert "url" in next(x for x in out.splitlines() if "Items[].Link" in x)
    assert "! sensitive-looking" in next(x for x in out.splitlines() if "Items[].Link" in x)
    assert "email-like" in out and "ip-like" in out
    assert "! may be free text" in out
    assert "epoch seconds-like" in out and "decimal" in out and "id-like" not in out
    assert "bool" in out and "null" in out


def test_generated_and_data_keys_are_collapsed(ayin, export_file):
    out = ok(ayin("inspect", export_file))

    assert "Messages.Chats.*[].Content" in out  # "Chat History with ..." keys became *
    assert "Messages.ByDay.*" in out  # date-like keys
    assert "Messages.Handles.*" in out and "Messages.Ids.*" in out
    assert "collapsed, keys not shown" in out
    assert "Language" in out  # ordinary field names stay


def test_hide_keys_replaces_every_key(ayin, export_file):
    out = ok(ayin("inspect", export_file, "--hide-keys"))

    for name in ("Activity", "Watch History", "Language", "Date", "Messages"):
        assert name not in out
    assert "<key 1>" in out and "KEYS  hidden" in out


def test_output_is_deterministic(ayin, export_file):
    assert ok(ayin("inspect", export_file)) == ok(ayin("inspect", export_file))


# --- the guard -------------------------------------------------------------------------------


def test_guard_refuses_when_a_value_would_be_printed(monkeypatch, ayin, export_file):
    original = inspector.string_hint
    monkeypatch.setattr(inspector, "string_hint", lambda v: original(v) + " " + v)

    code, out, err = ayin("inspect", export_file)

    assert code == 1 and out == ""
    assert "refused to print" in err and "--hide-keys" in err
    assert_no_markers(out, err)


def test_guard_refuses_a_number_in_the_output():
    assert inspector.leaked_tokens("PATH 12345 x", set()) == 1
    assert inspector.leaked_tokens("IN 12,345", set()) == 0  # counts use separators
    assert inspector.leaked_tokens("Name  string  1  0", set()) == 0


def test_guard_allows_printed_keys_and_vocabulary_only():
    assert (
        inspector.leaked_tokens('"Watch History".Items[]  array', {"Watch History", "Items"}) == 0
    )
    assert inspector.leaked_tokens("something unexpected", set()) == 2


def test_innocuous_values_do_not_trigger_the_guard(tmp_path, ayin):
    # A value equal to one of our own words ("text") carries no information.
    path = tmp_path / "w.json"
    path.write_text(json.dumps([{"Type": "text", "Kind": "string", "Date": "date"}]))

    assert ok(ayin("inspect", path)).startswith("FORMAT")


# --- formats and limits ----------------------------------------------------------------------


def test_jsonl_with_bad_lines(tmp_path, ayin):
    path = tmp_path / "log.jsonl"
    lines = [json.dumps({"time": "2024-01-01T00:00:00Z", "who": "ZXQVALUEALPHA"})] * 5
    lines.insert(2, "this is not json ZXQVALUEALPHA")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    out = ok(ayin("inspect", path))

    assert "JSON Lines, 5 records" in out
    assert "SKIPPED  1 lines could not parse: 3" in out
    assert "[].time" in out and "iso datetime UTC" in out
    assert_no_markers(out)


def test_not_json_is_an_error_without_content(tmp_path, ayin):
    path = tmp_path / "bad.json"
    path.write_text("ZXQVALUEALPHA is not { json", encoding="utf-8")

    code, out, err = ayin("inspect", path)

    assert code == 1 and "not valid JSON" in err
    assert_no_markers(out, err)


def test_utf16_bom_files_are_read(tmp_path, ayin):
    path = tmp_path / "u16.json"
    path.write_bytes(json.dumps([{"a": 1}]).encode("utf-16"))

    assert "[].a" in ok(ayin("inspect", path))


def test_size_limit_is_checked_before_loading(tmp_path, ayin, monkeypatch):
    path = tmp_path / "big.json"
    path.write_text(json.dumps(fake_export()))
    monkeypatch.setattr(type(path), "read_bytes", lambda self: pytest.fail("loaded"))

    code, _, err = ayin("inspect", path, "--max-size-mb", "0.0001")

    assert code == 1 and "over the limit" in err and "--max-size-mb" in err


def test_missing_file_and_directory(tmp_path, ayin):
    assert ayin("inspect", tmp_path / "nope.json")[0] == 1
    assert ayin("inspect", tmp_path)[0] == 1


def test_needs_no_data_dir_and_writes_nothing(tmp_path, ayin, export_file):
    before = sorted(p.name for p in tmp_path.iterdir())
    ok(ayin("inspect", export_file))
    assert sorted(p.name for p in tmp_path.iterdir()) == before


# --- zip -------------------------------------------------------------------------------------


def make_zip(path, members: dict[str, bytes]):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)


def test_zip_entries_are_inspected_in_memory(tmp_path, ayin):
    path = tmp_path / "export.zip"
    export = json.dumps(fake_export()).encode()
    make_zip(
        path,
        {
            "Activity/watch.json": export,
            "alice_ZXQFRIEND_2024.json": b'[{"a": "ZXQVALUEALPHA"}]',
            "readme.txt": b"ZXQMESSAGE",
            "photos/1.jpg": b"\xff\xd8",
        },
    )
    before = sorted(p.name for p in tmp_path.iterdir())

    out = ok(ayin("inspect", path))

    assert "ARCHIVE  4 entries, 2 inspected, 2 skipped (not JSON)" in out
    assert "FILE  Activity/watch.json" in out
    assert "FILE  <file 2>" in out  # a name that looks personal is not printed
    assert_no_markers(out)
    assert sorted(p.name for p in tmp_path.iterdir()) == before  # nothing extracted


def test_zip_entry_count_limit(tmp_path, ayin):
    path = tmp_path / "many.zip"
    make_zip(path, {f"f{i}.json": b"[]" for i in range(6)})

    code, _, err = ayin("inspect", path, "--max-entries", "5")

    assert code == 1 and "6 entries" in err and "--max-entries" in err


def test_zip_total_size_limit_and_bomb(tmp_path, ayin):
    path = tmp_path / "bomb.zip"
    make_zip(path, {"a.json": b"[" + b"0," * 400_000 + b"0]"})  # ~800 KB, compresses to tiny

    code, _, err = ayin("inspect", path, "--max-size-mb", "0.5")

    assert code == 1 and "expands" in err and "--max-size-mb" in err


def test_zip_without_json(tmp_path, ayin):
    path = tmp_path / "x.zip"
    make_zip(path, {"a.txt": b"hi"})

    code, _, err = ayin("inspect", path)

    assert code == 1 and "no JSON files" in err


def test_broken_zip_is_not_treated_as_json(tmp_path, ayin):
    path = tmp_path / "broken.zip"
    path.write_bytes(b"PK\x03\x04 not really")

    code, out, err = ayin("inspect", path)

    assert code == 1 and out == ""
    assert "ZIP" in err or "valid JSON" in err


# --- path syntax -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "a.b.c",
        'Activity."Watch History".Items[].Date',
        "[].time",
        "Messages.Chats.*[].Content",
        'a."x.y"',
        '"with \\"quote\\"".b',
        "a[][]",
        '"*"',
        "*",
    ],
)
def test_path_round_trip(text):
    assert jsonpath.format_path(jsonpath.parse(text)) == text


def test_path_distinguishes_a_star_key_from_a_map():
    assert jsonpath.parse("*") == [jsonpath.Step("any")]
    assert jsonpath.parse('"*"') == [jsonpath.Step("key", "*")]
    assert jsonpath.quote_key("*") == '"*"'


@pytest.mark.parametrize("bad", [".a", "a.", "a b", 'a."x', "a..b", "a[x]"])
def test_bad_paths(bad):
    with pytest.raises(jsonpath.PathError) as exc:
        jsonpath.parse(bad)
    assert bad not in str(exc.value) or len(bad) < 3


def test_deep_nesting_is_cut_off(tmp_path, ayin):
    value: object = 1
    for _ in range(60):
        value = {"a": value}
    path = tmp_path / "deep.json"
    path.write_text(json.dumps(value))

    out = ok(ayin("inspect", path))

    assert "nesting deeper than 40 levels is not shown" in out

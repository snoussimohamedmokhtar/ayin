import json
import re
import tracemalloc
import zipfile
from pathlib import Path

import pytest

from ayin.generators.fake_takeout import build
from ayin.takeout import inspect as inspect_module
from ayin.takeout.archive import TakeoutError
from ayin.takeout.inspect import inspect_takeout, leaked_tokens

YT = "Takeout/YouTube and YouTube Music/history/"
FORBIDDEN = ["ZZ", "watch-history", "ZZPLAYLIST", "Records", "IMG", "takeout-2026"]


def report(path, **options) -> str:
    return inspect_takeout([path], **options)


def write_zip(path: Path, files: dict[str, bytes | str]) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return path


def row(text: str, name: str) -> list[str]:
    return next(line.split() for line in text.splitlines() if line.startswith(name))


@pytest.fixture
def takeout(tmp_path):
    return tmp_path, build(tmp_path)


def test_counts_match_what_was_planted(takeout):
    folder, truth = takeout
    text = report(folder)

    assert f"{truth.members} members" in text
    assert "no part missing" in text
    assert "3 zip files" in text
    assert re.search(rf"Chrome json\s+\(1 files inspected, {truth.chrome_records} records\)", text)
    assert re.search(rf"My Activity json\s+\(1 files inspected, {truth.activity_records} ", text)
    assert f"Fit csv  ({truth.fit_files} files inspected" in text
    youtube_json = truth.watch_records + truth.search_records
    assert f"YouTube json  (2 files inspected, {youtube_json} records)" in text


def test_html_only_items_are_listed(takeout):
    folder, truth = takeout
    text = report(folder)
    section = text.split("RE-EXPORT AS JSON")[1].split("STRUCTURE")[0]

    for item in truth.html_only:
        assert item in section
    assert "Chrome" not in section
    assert "YouTube" not in section


def test_distinct_days_match(takeout):
    folder, truth = takeout
    text = report(folder)
    youtube = text.split("STRUCTURE  YouTube json")[1]

    assert re.search(r"TIME  \[\]\.time  spans \d+ days, (\d+) distinct days", youtube)


def test_nothing_private_is_printed(takeout):
    folder, _ = takeout
    for options in ({}, {"show_keys": True}):
        text = report(folder, **options)
        for marker in FORBIDDEN:
            assert marker not in text


def test_unknown_keys_are_hidden_by_default_and_named_on_request(tmp_path):
    zip_ = write_zip(
        tmp_path / "t.zip",
        {
            YT + "watch-history.json": json.dumps(
                [{"title": "x", "Alice Martin": "y", "time": "2026-01-01T00:00:00Z"}]
            )
        },
    )

    hidden = report(zip_)
    shown = report(zip_, show_keys=True)

    assert "Alice" not in hidden and "<key 1>" in hidden
    assert "title" in hidden and "time" in hidden
    assert "Alice Martin" in shown


@pytest.mark.parametrize(
    "options",
    [{"style": "french"}, {"style": "upper"}, {"top": None}],
)
def test_other_account_languages_and_layouts_are_recognised(tmp_path, options):
    truth = build(tmp_path, **options)
    text = report(tmp_path)

    assert row(text, "YouTube")[1] == "5"
    assert "My Activity Search" in text.split("RE-EXPORT AS JSON")[1]
    assert f"{truth.chrome_records} records" in text
    assert "ZZ" not in text


def test_a_missing_part_is_reported(tmp_path):
    build(tmp_path, drop_part=2)

    assert "parts missing 2" in report(tmp_path)


def test_empty_lists_broken_json_and_ragged_csv_do_not_stop_the_report(tmp_path):
    zip_ = write_zip(
        tmp_path / "t.zip",
        {
            YT + "watch-history.json": "[]",
            YT + "search-history.json": "[{ZZ broken",
            "Takeout/Fit/Daily activity metrics/2026-01-01.csv": (
                "\ufeffStart time,Step count\r\n2026-01-01,5\r\n2026-01-02\r\n2026-01-03,7,9\r\n"
            ),
        },
    )
    text = report(zip_)

    assert "1 files could not parse" in text
    assert "ZZ" not in text
    assert "Fit csv" in text


def test_an_optional_section_missing_lowers_its_count(tmp_path):
    def records(with_subtitles: bool):
        rec = {"title": "t", "time": "2026-01-01T00:00:00Z"}
        if with_subtitles:
            rec["subtitles"] = [{"name": "n"}]
        return [rec] * 5

    full = write_zip(tmp_path / "a.zip", {YT + "w.json": json.dumps(records(True))})
    bare = write_zip(tmp_path / "b.zip", {YT + "w.json": json.dumps(records(False))})

    assert "[].subtitles[]  5 records" in report(full)
    assert "subtitles" not in report(bare)


def test_a_map_with_very_many_keys_is_folded(tmp_path):
    big = {f"ZZkey{i}": {"time": "2026-01-01T00:00:00Z"} for i in range(500)}
    zip_ = write_zip(tmp_path / "t.zip", {YT + "watch-history.json": json.dumps(big)})

    hidden = report(zip_)
    shown = report(zip_, show_keys=True)

    assert "ZZkey" not in hidden
    assert shown.count("1 records") <= 60
    assert "500 records" in hidden


def test_record_and_size_limits(tmp_path):
    build(tmp_path)

    assert "first 10 records only" in report(tmp_path, max_records=10)
    assert "files too large" in report(tmp_path, max_member_mb=0.00001)


def test_reports_are_deterministic(takeout):
    folder, _ = takeout

    assert report(folder) == report(folder)


def test_the_guard_counts_short_words_and_long_numbers():
    assert leaked_tokens("TAKEOUT 3 zip files", set()) == 0
    assert leaked_tokens("ab", set()) == 1
    assert leaked_tokens("12 123 1234", set()) == 1
    assert leaked_tokens("title time", {"title", "time"}) == 0


def test_a_leak_stops_the_report_without_quoting_it(tmp_path, monkeypatch):
    build(tmp_path)
    original = inspect_module.render
    monkeypatch.setattr(
        inspect_module, "render", lambda *a, **k: original(*a, **k) + "\nZZLEAKEDWORD"
    )

    with pytest.raises(TakeoutError) as caught:
        inspect_takeout([tmp_path])

    assert "ZZLEAKEDWORD" not in str(caught.value)


def test_memory_stays_bounded_for_a_large_member(tmp_path):
    records = [{"title": "t", "time": "2026-01-01T00:00:00Z", "titleUrl": "u"}] * 120_000
    zip_ = write_zip(tmp_path / "t.zip", {YT + "watch-history.json": json.dumps(records)})
    size = zip_.stat().st_size

    tracemalloc.start()
    text = report(zip_)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert "120,000 records" in text or "120000 records" in text
    assert peak < 40_000_000, (peak, size)


# --- through the real CLI -----------------------------------------------------------------


def test_cli_needs_no_data_dir_and_writes_nothing(tmp_path, monkeypatch, ayin):
    monkeypatch.delenv("AYIN_DATA_DIR", raising=False)
    build(tmp_path)
    before = sorted(p.name for p in tmp_path.iterdir())
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    code, out, err = ayin("takeout", "inspect", tmp_path)

    assert code == 0, err
    assert "RE-EXPORT AS JSON" in out
    assert sorted(p.name for p in tmp_path.iterdir() if p.name != "cwd") == before
    assert list(cwd.iterdir()) == []


def test_cli_leaves_a_set_data_dir_alone(tmp_path, monkeypatch, ayin):
    data = tmp_path / "data"
    data.mkdir()
    (data / "keep.txt").write_text("x")
    monkeypatch.setenv("AYIN_DATA_DIR", str(data))
    exports = tmp_path / "exports"
    exports.mkdir()
    build(exports)

    assert ayin("takeout", "inspect", exports)[0] == 0
    assert [p.name for p in data.iterdir()] == ["keep.txt"]


def test_cli_errors_do_not_echo_paths(tmp_path, ayin):
    code, _, err = ayin("takeout", "inspect", tmp_path / "ZZsecret")
    assert code != 0 and "ZZsecret" not in err

    empty = tmp_path / "ZZempty"
    empty.mkdir()
    code, _, err = ayin("takeout", "inspect", empty)
    assert code != 0 and "ZZempty" not in err and "no zip" in err


# --- extracted folders ----------------------------------------------------------------------


def test_an_extracted_folder_gives_the_same_structure_as_the_zips(tmp_path):
    zips = tmp_path / "zips"
    zips.mkdir()
    build(zips)
    folder = tmp_path / "folder"
    for z in sorted(zips.glob("*.zip")):
        with zipfile.ZipFile(z) as archive:
            archive.extractall(folder)

    from_zips = report(zips)
    from_folder = report(folder)

    assert "1 folders" in from_folder.splitlines()[0] and "0 zip files" in from_folder
    assert "export 1: folder" in from_folder
    body = lambda text: text[text.index("PRODUCT") :]  # noqa: E731
    assert body(from_folder) == body(from_zips)
    for marker in FORBIDDEN:
        assert marker not in from_folder


def test_a_folder_next_to_zips_is_a_separate_export(tmp_path):
    build(tmp_path)
    (tmp_path / "Takeout" / "Chrome").mkdir(parents=True)
    (tmp_path / "Takeout" / "Chrome" / "History.json").write_text(
        json.dumps({"Browser History": [{"time_usec": 1}]})
    )

    text = report(tmp_path)

    assert "3 zip files and 1 folders in 2 exports" in text

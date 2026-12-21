import re
import tracemalloc
import zipfile
from pathlib import Path

import pytest

from ayin.generators.fake_takeout_html import build
from ayin.takeout import htmlinspect
from ayin.takeout import inspect as inspect_module
from ayin.takeout.archive import TakeoutError
from ayin.takeout.inspect import inspect_takeout

FORBIDDEN = ["ZZ", "http", "watch-history", "search-history", "MyActivity", "takeout-2026"]


def report(path, **options) -> str:
    return inspect_takeout([path], **options)


def structures(text: str) -> dict[str, str]:
    """The STRUCTURE blocks of the report, keyed by label."""
    blocks = {}
    for block in re.split(r"\n(?=STRUCTURE )", text)[1:]:
        label = re.match(r"STRUCTURE  (.*?) html", block)
        if label:
            blocks[label.group(1)] = block
    return blocks


def date_texts(block: str) -> int:
    counts = [int(n) for n in re.findall(r"DATES .*\((\d+) texts?\)", block)]
    return max(counts) if counts else 0


def unrecognised(block: str) -> int:
    found = re.search(r"RECORDS WITHOUT A RECOGNISED DATE\s+(\d+)", block)
    return int(found.group(1)) if found else 0


def assert_private(text: str) -> None:
    for word in FORBIDDEN:
        assert word not in text, word


@pytest.mark.parametrize("language", ["english", "french", "arabic"])
def test_records_unrecognised_and_days_match_the_truth(tmp_path, language):
    truth = build(tmp_path, language=language, unrecognised=4, missing_content=3)
    blocks = structures(report(tmp_path))

    assert set(blocks) >= {
        "My Activity Search",
        "My Activity YouTube",
        "My Activity Maps",
        "My Activity Gmail",
        "My Activity Play Store",
        "My Activity Android",
    }
    for label, block in blocks.items():
        if label not in truth.records:  # YouTube history: two files under one label
            assert "2 files inspected" in block
            assert f"{2 * truth.records['YouTube history watch']} records)" in block
            assert unrecognised(block) == 2 * truth.unrecognised["YouTube history watch"]
            continue
        assert f"{truth.records[label]} records)" in block, label
        assert unrecognised(block) == truth.unrecognised[label], label
        assert date_texts(block) == truth.records[label] - truth.unrecognised[label], label
        assert f"{truth.distinct_days[label]} distinct days" in block, label
    assert_private(report(tmp_path))


def test_language_is_named(tmp_path):
    for language, name in [("english", "English"), ("french", "French"), ("arabic", "Arabic")]:
        out = tmp_path / language
        build(out, language=language)
        assert f"LANGUAGE  {name}" in report(out)


def test_folder_report_equals_zip_report(tmp_path):
    build(tmp_path / "z")
    build(tmp_path / "f", as_folder=True)
    zipped = report(tmp_path / "z")
    folder = report(tmp_path / "f")

    assert structures(zipped) == structures(folder)


@pytest.mark.parametrize(
    ("form", "expected"),
    [("abbrev", "CE"), ("offset", "offset"), ("none", "none")],
)
def test_zone_forms(tmp_path, form, expected):
    build(tmp_path, zone_form=form)
    text = report(tmp_path)

    zone_lines = [line for line in text.splitlines() if line.strip().startswith("ZONE")]
    assert zone_lines
    assert all(expected in line for line in zone_lines)


def test_ambiguous_zone_is_flagged(tmp_path):
    build(tmp_path, zone_form="ambiguous")
    text = report(tmp_path)

    assert "AMBIGUOUS ZONE" in text
    assert "IST" in text


def test_mixed_zones_add_up_to_the_planted_dates(tmp_path):
    truth = build(tmp_path, zone_form="mixed")
    block = structures(report(tmp_path))["My Activity Search"]
    line = next(x for x in block.splitlines() if x.strip().startswith("ZONE") and "CET" in x)
    total = sum(int(n) for n in re.findall(r"(\d+)(?:\s|$)", line.split("ZONE", 1)[1]))

    assert total == truth.records["My Activity Search"]


@pytest.mark.parametrize(
    "options",
    [
        {"extra_layer": True},
        {"upper": True},
        {"unclosed": True},
        {"one_line": True},
        {"narrow_space": True},
        {"upper": True, "unclosed": True, "one_line": True, "extra_layer": True},
    ],
)
def test_odd_shapes_still_find_every_record(tmp_path, options):
    truth = build(tmp_path, **options)
    text = report(tmp_path)

    for label, block in structures(text).items():
        expected = truth.records.get(label, 2 * truth.records["YouTube history watch"])
        assert f"{expected} records)" in block, label
        assert unrecognised(block) == 0
    assert_private(text)


def test_unknown_names_are_hidden_unless_asked(tmp_path):
    build(tmp_path, extra_layer=True)
    hidden = report(tmp_path)
    shown = report(tmp_path, show_keys=True)

    assert "<key " in hidden
    assert "ZZlayer" not in hidden and "ZZattr" not in hidden
    assert "ZZlayer" in shown or "ZZattr" in shown
    for text in (hidden, shown):
        for word in ("http", "ZZ" + "PRIVATE"):
            assert word not in text


def test_no_private_text_with_show_keys(tmp_path):
    build(tmp_path, language="french", folders="french")
    text = report(tmp_path, show_keys=True)

    for word in ("http", "watch-history"):
        assert word not in text


def test_missing_content_is_counted_as_empty(tmp_path):
    build(tmp_path, missing_content=6)
    block = structures(report(tmp_path))["My Activity Search"]

    assert re.search(r"\s6\s+element", block) or "EMPTY" in block
    assert "40 records)" in block


def test_empty_and_broken_html_do_not_stop_the_report(tmp_path):
    path = tmp_path / "t.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Takeout/My Activity/Search/MyActivity.html", "")
        z.writestr("Takeout/My Activity/Maps/MyActivity.html", "<html><body><div class='a")
        z.writestr("Takeout/My Activity/Gmail/MyActivity.html", "<html><body><p>hello</p>")
    text = report(path)

    assert "html" in text
    assert "hello" not in text


def test_no_repeating_record_is_reported(tmp_path):
    path = tmp_path / "t.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Takeout/My Activity/Search/MyActivity.html", "<html><body><p>x</p></body>")
    text = report(path)

    assert "no repeating record" in text


def test_max_records_limits_the_read(tmp_path):
    build(tmp_path, count=40)
    text = report(tmp_path, max_records=10)

    assert "first 10 records only" in text


def test_max_member_mb_skips_big_files(tmp_path):
    build(tmp_path)
    text = report(tmp_path, max_member_mb=0.00001)

    assert "too large" in text


def test_report_is_deterministic(tmp_path):
    build(tmp_path)
    assert report(tmp_path) == report(tmp_path)


def test_guard_refuses_a_leak_without_quoting_it(tmp_path, monkeypatch):
    build(tmp_path)
    real = htmlinspect.render_structure

    def leaky(label, s):
        lines, printed = real(label, s)
        return [*lines, "NOTE  secretleakword"], printed

    monkeypatch.setattr(htmlinspect, "render_structure", leaky)
    with pytest.raises(TakeoutError) as caught:
        report(tmp_path)

    assert "secretleakword" not in str(caught.value)


def _peak(path) -> int:
    tracemalloc.start()
    report(path)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return peak


def test_memory_does_not_grow_with_the_page(tmp_path):
    build(tmp_path / "small", count=60)
    build(tmp_path / "big", count=480)
    with zipfile.ZipFile(next((tmp_path / "big").glob("*.zip"))) as z:
        big_size = sum(i.file_size for i in z.infolist())
    with zipfile.ZipFile(next((tmp_path / "small").glob("*.zip"))) as z:
        small_size = sum(i.file_size for i in z.infolist())

    assert big_size > 6 * small_size
    # The page is never held; what grows is one counter entry per distinct minute and per
    # duplicate-check key, far less than the 8 times more records.
    assert _peak(tmp_path / "big") < 3 * _peak(tmp_path / "small")


def test_csv_bom_and_ragged_rows_are_counted(tmp_path):
    path = tmp_path / "t.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(
            "Takeout/Fit/Daily activity metrics/2026-03-20.csv",
            b"\xef\xbb\xbfDate,Steps,Calories\n2026-03-20,100,5\n2026-03-21,200\n"
            b"2026-03-22,300,7,9\n\n",
        )
    text = report(path)

    assert "files with a BOM 1" in text
    assert "rows shorter than the header 1" in text
    assert "rows longer than the header 1" in text


def test_the_real_cli_on_fake_html(tmp_path, monkeypatch, capsys):
    from ayin.cli import main

    build(tmp_path)
    monkeypatch.delenv("AYIN_DATA_DIR", raising=False)
    before = sorted(p.name for p in tmp_path.iterdir())
    code = main(["takeout", "inspect", str(tmp_path)])
    out = capsys.readouterr().out

    assert code == 0
    assert "STRUCTURE  My Activity Search html" in out
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    assert_private(out)


def test_module_exposes_no_network(tmp_path):
    assert not hasattr(inspect_module, "urlopen")
    assert Path(htmlinspect.__file__).read_text(encoding="utf-8").count("socket") == 0

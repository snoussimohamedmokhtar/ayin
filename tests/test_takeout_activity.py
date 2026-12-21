import re

import pytest

from ayin.generators.fake_takeout_html import build
from ayin.takeout import activity
from ayin.takeout.archive import TakeoutError
from ayin.takeout.dateshape import date_shape
from ayin.takeout.inspect import inspect_takeout, leaked_tokens

ITEMS = [
    "My Activity Search",
    "My Activity YouTube",
    "My Activity Maps",
    "My Activity Gmail",
    "My Activity Play Store",
    "My Activity Android",
]


def report(path, **options) -> str:
    return inspect_takeout([path], **options)


def block_of(text: str, label: str) -> str:
    blocks = re.split(r"\n(?=STRUCTURE )", text)
    return next(b for b in blocks if b.startswith(f"STRUCTURE  {label} html"))


def section(block: str, start: str, stop: str | None = None) -> str:
    part = block.split(start, 1)[1]
    return part.split(stop, 1)[0] if stop else part


def rows(text: str) -> dict[str, int]:
    """'  name  count  percent' rows of a histogram as {name: count}."""
    found = {}
    for line in text.splitlines():
        match = re.match(r"  (.+?)  ([\d,]+)  [\d.]+%$", line)
        if match:
            found[match.group(1)] = int(match.group(2).replace(",", ""))
    return found


def hours(block: str, scope: str = "all items") -> list[int]:
    part = block.split(f"HOURS  {scope}\n", 1)[1]
    counts: list[int] = []
    for line in part.splitlines()[:6]:
        if line.startswith("  HOUR "):
            counts += [int(x.replace(",", "")) for x in line.split()[2:]]
    return counts


@pytest.mark.parametrize("language", ["english", "french", "arabic"])
def test_label_histogram_matches_the_planted_labels(tmp_path, language):
    truth = build(tmp_path, language=language, mix_labels=True, unknown_labels=4, count=60)
    text = report(tmp_path)

    for label in ITEMS:
        found = rows(section(block_of(text, label), "LABELS", "DATE SELECTION"))
        planted = dict(truth.labels[label])
        unknown = planted.pop("unknown", 0)
        for name, count in planted.items():
            assert found[name] == count, (label, name)
        assert sum(c for n, c in found.items() if n.startswith("<label")) == unknown
    assert "ZZ" not in text


def test_unknown_labels_are_numbered_not_printed(tmp_path):
    build(tmp_path, unknown_labels=6, count=90)
    text = report(tmp_path, show_keys=True)

    assert "<label 1>" in text
    assert "ZZVerb" not in text


def test_label_percentages_add_up(tmp_path):
    build(tmp_path, mix_labels=True, count=60)
    found = rows(section(block_of(report(tmp_path), "My Activity Search"), "LABELS", "DATE SEL"))

    assert sum(found.values()) == 60


def test_products_of_a_mixed_item(tmp_path):
    truth = build(tmp_path, other_item=True, count=60, language="french", folders="french")
    block = block_of(report(tmp_path), "My Activity other")
    found = rows(section(block, "PRODUCTS", "DATE SELECTION"))
    planted = dict(truth.products["My Activity other"])
    unknown = planted.pop("unknown")

    for name, count in planted.items():
        assert found[name] == count
    assert sum(c for n, c in found.items() if n.startswith("<product")) == unknown
    assert "ZZProduct" not in block


@pytest.mark.parametrize("language", ["english", "french", "arabic"])
def test_products_are_recognised_in_every_language(tmp_path, language):
    truth = build(tmp_path, other_item=True, language=language)
    found = rows(section(block_of(report(tmp_path), "My Activity other"), "PRODUCTS", "DATE SEL"))

    for name, count in truth.products["My Activity other"].items():
        if name != "unknown":
            assert found[name] == count


def test_single_product_items_have_no_product_table(tmp_path):
    build(tmp_path)
    assert "PRODUCTS" not in block_of(report(tmp_path), "My Activity Search")


def test_date_selection_counts_one_several_and_none(tmp_path):
    truth = build(tmp_path, count=50, several_dates=6, unrecognised=4, caption_dates=True)
    text = report(tmp_path)

    for label in ITEMS:
        planted = truth.dates[label]
        part = section(block_of(text, label), "DATE SELECTION", "TIMESTAMPS")
        assert f"records with exactly one  {planted['one']}\n" in part
        assert f"records with several  {planted['several']}\n" in part
        assert f"records with no  {planted['none']}\n" in part
        assert planted["several"] == 6 and planted["none"] == 4


def test_the_rule_is_proposed(tmp_path):
    build(tmp_path)
    text = report(tmp_path)

    assert "RULE  the record timestamp is the last date-shaped text" in text
    assert "caption cell dates are ignored" in text


@pytest.mark.parametrize("zone_form", ["abbrev", "offset", "mixed", "none"])
@pytest.mark.parametrize("language", ["english", "french", "arabic"])
def test_hours_days_first_and_last_match_the_truth(tmp_path, zone_form, language):
    truth = build(tmp_path, language=language, zone_form=zone_form, count=80, several_dates=5)
    text = report(tmp_path, local_offset="+01:00")

    for label in ITEMS:
        block = block_of(text, label)
        assert hours(block) == truth.hours[label], (label, zone_form)
        first, last, active = truth.days[label]
        assert f"ACTIVE DAYS  {active}  FIRST  {first}  LAST  {last}" in block


def test_another_local_offset_moves_the_hours(tmp_path):
    truth = build(tmp_path, count=80, zone_form="abbrev", local_offset=-300)
    text = report(tmp_path, local_offset="-05:00")

    assert hours(block_of(text, "My Activity Search")) == truth.hours["My Activity Search"]


def test_without_an_offset_hours_are_as_written(tmp_path):
    truth = build(tmp_path, zone_form="abbrev", local_offset=0)
    text = report(tmp_path)
    block = block_of(text, "My Activity Search")

    assert "TIMESTAMPS  as written" in block
    # as written, with CET and CEST both shown: the wall clock of the page
    assert sum(hours(block)) == truth.records["My Activity Search"]


def test_ambiguous_zones_are_skipped_and_counted(tmp_path):
    truth = build(tmp_path, zone_form="ambiguous", count=30)
    block = block_of(report(tmp_path, local_offset="+01:00"), "My Activity Search")

    assert f"skipped ambiguous or unknown zone {truth.skipped_zone['My Activity Search']}" in block
    assert "no timestamps" in block


def test_per_product_hours_for_a_mixed_item(tmp_path):
    build(tmp_path, other_item=True, count=60)
    block = block_of(report(tmp_path, local_offset="+01:00"), "My Activity other")

    assert "HOURS  product Search" in block
    assert "HOURS  product <product 1>" in block
    total = sum(hours(block))
    scopes = re.findall(r"^HOURS  product (.+)$", block, flags=re.M)
    assert {"Search", "Maps", "Discover", "Ads", "<product 1>"} <= set(scopes)
    parts = sum(sum(hours(block, f"product {name}")) for name in scopes)
    assert parts == total == 60


def test_a_bad_local_offset_is_refused(tmp_path):
    build(tmp_path)
    for bad in ("+1", "1:00", "+25:00", "UTC"):
        with pytest.raises(TakeoutError):
            report(tmp_path, local_offset=bad)


def test_folder_report_equals_zip_report_with_activity(tmp_path):
    build(tmp_path / "z", mix_labels=True, other_item=True)
    build(tmp_path / "f", mix_labels=True, other_item=True, as_folder=True)

    assert (
        report(tmp_path / "z", local_offset="+01:00").split("STRUCTURE", 1)[1]
        == report(tmp_path / "f", local_offset="+01:00").split("STRUCTURE", 1)[1]
    )


def test_odd_html_shapes_keep_the_activity_counts(tmp_path):
    truth = build(
        tmp_path, upper=True, unclosed=True, one_line=True, extra_layer=True, mix_labels=True
    )
    block = block_of(report(tmp_path), "My Activity Search")
    found = rows(section(block, "LABELS", "DATE SELECTION"))

    assert found["Searched for"] == truth.labels["My Activity Search"]["Searched for"]


def test_missing_content_gives_records_without_a_label(tmp_path):
    build(tmp_path, missing_content=5, count=40)
    block = block_of(report(tmp_path), "My Activity Search")

    assert "records without a label  5" in block


def test_no_private_text_anywhere(tmp_path):
    build(
        tmp_path,
        mix_labels=True,
        unknown_labels=5,
        other_item=True,
        several_dates=3,
        caption_dates=True,
        count=60,
    )
    for options in ({}, {"show_keys": True}):
        text = report(tmp_path, local_offset="+01:00", **options)
        for word in ("ZZ", "http", "example", "ZZVerb", "ZZProduct"):
            assert word not in text


# --- the tables and helpers ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Searched for", "Searched for"),
        ("Searched for\u00a0", "Searched for"),
        ("searched for", "Searched for"),
        ("Used Maps", "Used"),
        ("A recherché", "Searched for"),
        ("A utilisé", "Used"),
        ("a utilise", "Used"),
        ("Recherche :", "Searched for"),
        ("بحثت عن", "Searched for"),
        ("زرت", "Visited"),
        ("Subscribed to", "Subscribed to"),
        ("Vous êtes abonné à", "Subscribed to"),
    ],
)
def test_label_table(text, name):
    assert activity.match_label(text) == name


@pytest.mark.parametrize("text", ["", "Usedful", "Hello world", "Searchedfor", "ZZ title"])
def test_unknown_labels_do_not_match(text):
    assert activity.match_label(text) is None


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Search", "Search"),
        ("Google Play Store", "Google Play Store"),
        ("Play Store", "Google Play Store"),
        ("Recherche d'images", "Image Search"),
        ("Google Maps", "Maps"),
        ("Gemini Apps", "Gemini Apps"),
        ("Découvrir", "Discover"),
        ("الإعلانات", "Ads"),
        ("Google Lens", "Lens"),
        ("youtube", "YouTube"),
    ],
)
def test_product_table(text, name):
    assert activity.match_product(text) == name


def test_unknown_product_does_not_match():
    assert activity.match_product("Some Other Thing") is None


def test_shape_carries_minute_and_offset():
    shape = date_shape("Mar 20, 2026, 12:05:00 AM CEST")
    assert (shape.minute, shape.offset) == (5, 120)
    shape = date_shape("20 mars 2026, 23:10:00 UTC-03:30")
    assert (shape.minute, shape.offset) == (23 * 60 + 10, -210)
    shape = date_shape("Mar 20, 2026, 7:00 PM")
    assert (shape.minute, shape.offset) == (19 * 60, None)
    assert date_shape("Mar 20, 2026, 7:00 IST").offset is None
    assert date_shape("Mar 20, 2026").minute is None
    assert date_shape("Mar 20, 2026, 12:00 PM").minute == 720


def test_conversion_crosses_midnight():
    stats = activity.ActivityStats(local_offset=60)
    shape = date_shape("Mar 20, 2026, 11:30:00 PM UTC")
    day, minute = stats._local(shape)
    other = date_shape("Mar 21, 2026, 12:00:00 AM")
    assert minute == 30  # 00:30 local
    assert day == other.day


def test_label_rows_are_capped_at_thirty():
    stats = activity.ActivityStats()
    for n in range(50):
        stats.add_record(label=f"title {n}", product=None, dates=[], has_cell=True)
    lines = activity._histogram(stats.labels, "label", stats.records)

    assert len(lines) == 31
    assert lines[-1].strip().startswith("20 more labels not shown")


def test_distinct_unknowns_are_bounded():
    stats = activity.ActivityStats()
    for n in range(activity.MAX_DISTINCT + 100):
        stats.add_record(label=f"title {n}", product=f"p {n}", dates=[], has_cell=True)

    assert len(stats.labels) <= activity.MAX_DISTINCT + 1
    assert len(stats.products) <= activity.MAX_DISTINCT + 1
    assert sum(stats.labels.values()) == stats.records


# --- the guard -------------------------------------------------------------------------------


def test_guard_allows_iso_dates_only_on_the_active_days_line():
    allowed = "  ACTIVE DAYS  12  FIRST  2026-03-20  LAST  2026-04-28"
    assert leaked_tokens(allowed, set()) == 0
    assert leaked_tokens("  FIRST  2026-03-20", set()) > 0
    assert leaked_tokens("NOTE  2026-03-20", set()) > 0
    assert leaked_tokens("  ACTIVE DAYS  12  FIRST  2026", set()) > 0
    assert leaked_tokens("  ACTIVE DAYS  12  FIRST  20260320", set()) > 0
    assert leaked_tokens("  ACTIVE DAYS  12  FIRST  2026-03-20 secret", set()) > 0


def test_guard_refuses_a_leaked_label(tmp_path, monkeypatch):
    build(tmp_path)
    real = activity.render

    def leaky(stats):
        return [*real(stats)[0], "  secretlabelword  1  1.0%"], set()

    monkeypatch.setattr(activity, "render", leaky)
    with pytest.raises(TakeoutError) as caught:
        report(tmp_path)

    assert "secretlabelword" not in str(caught.value)


def test_the_real_cli_with_a_local_offset(tmp_path, monkeypatch, capsys):
    from ayin.cli import main

    truth = build(tmp_path, count=50, zone_form="abbrev")
    monkeypatch.delenv("AYIN_DATA_DIR", raising=False)
    before = sorted(p.name for p in tmp_path.iterdir())

    code = main(["takeout", "inspect", str(tmp_path), "--local-offset", "+01:00"])
    out = capsys.readouterr().out

    assert code == 0
    assert "converted to local offset +01:00" in out
    assert hours(block_of(out, "My Activity Search")) == truth.hours["My Activity Search"]
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    assert main(["takeout", "inspect", str(tmp_path)]) == 0
    assert "TIMESTAMPS  as written" in capsys.readouterr().out


def test_the_real_cli_refuses_a_bad_offset(tmp_path, monkeypatch, capsys):
    from ayin.cli import main

    build(tmp_path)
    monkeypatch.delenv("AYIN_DATA_DIR", raising=False)
    code = main(["takeout", "inspect", str(tmp_path), "--local-offset", "tomorrow"])

    assert code != 0
    assert "tomorrow" not in capsys.readouterr().out

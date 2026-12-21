import json
import re
import zipfile
from collections import Counter

import pytest

from ayin.generators.fake_takeout import build as build_takeout
from ayin.generators.fake_takeout_html import build
from ayin.takeout import activity
from ayin.takeout.archive import TakeoutError
from ayin.takeout.dateshape import date_shape
from ayin.takeout.inspect import inspect_takeout

ITEMS = [
    "My Activity Search",
    "My Activity YouTube",
    "My Activity Maps",
    "My Activity Gmail",
    "My Activity Play Store",
    "My Activity Android",
]


def report(path, **options) -> str:
    return inspect_takeout([path], local_offset=options.pop("local_offset", "+01:00"), **options)


def block_of(text: str, label: str) -> str:
    blocks = re.split(r"\n(?=STRUCTURE )", text)
    return next(b for b in blocks if b.startswith(f"STRUCTURE  {label} "))


def write_zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return path


# --- 1. clusters --------------------------------------------------------------------------


def expected(minutes: Counter):
    records = sum(minutes.values())
    per_hour_records, per_hour_minutes = [0] * 24, [0] * 24
    for minute, count in minutes.items():
        hour = minute % 1440 // 60
        per_hour_records[hour] += count
        per_hour_minutes[hour] += 1
    ratios = [r / m if m else 0 for r, m in zip(per_hour_records, per_hour_minutes, strict=True)]
    shared = sum(c for c in minutes.values() if c >= 6)
    return records, len(minutes), ratios, 100 * shared / records, sorted(minutes.values())[::-1][:5]


def parse_clusters(block: str, scope: str = "all items"):
    part = block.split(f"CLUSTERS  {scope}  ", 1)[1].split("\n\n", 1)[0].split("\nHOURS", 1)[0]
    head = re.match(r"RECORDS  ([\d,]+)  DISTINCT MINUTES  ([\d,]+)", part)
    ratios = []
    for line in part.splitlines():
        if line.startswith("  PER MINUTE"):
            ratios += [float(x) for x in line.split()[3:]]
    share = float(re.search(r"OTHERS  ([\d.]+)%", part).group(1))
    largest = [int(x) for x in part.split("LARGEST CLUSTERS", 1)[1].split()]
    return int(head.group(1)), int(head.group(2)), ratios, share, largest


@pytest.mark.parametrize("zone_form", ["abbrev", "offset", "none"])
def test_clusters_match_the_planted_batches(tmp_path, zone_form):
    truth = build(tmp_path, count=80, batch_clusters=4, batch_size=8, zone_form=zone_form)
    text = report(tmp_path)

    for label in ITEMS:
        records, distinct, ratios, share, largest = expected(truth.local_minutes[label])
        got = parse_clusters(block_of(text, label))
        assert got[0] == records and got[1] == distinct, label
        assert got[2] == pytest.approx(ratios, abs=0.05), label
        assert got[3] == pytest.approx(share, abs=0.05), label
        assert got[4] == largest, label
        assert largest[0] == 8 and share >= 40


def test_without_batches_nothing_is_shared(tmp_path):
    truth = build(tmp_path, count=40)
    got = parse_clusters(block_of(report(tmp_path), "My Activity Play Store"))

    assert got[3] == 0.0
    assert max(got[4]) == max(truth.local_minutes["My Activity Play Store"].values())


def test_spikes_show_in_the_hours_they_were_planted(tmp_path):
    build(tmp_path, count=60, batch_clusters=4, batch_size=8, batch_hours=(4, 10, 16, 22))
    _, _, ratios, _, _ = parse_clusters(
        block_of(report(tmp_path, local_offset="+00:00"), "My Activity Play Store")
    )
    spikes = [hour for hour, ratio in enumerate(ratios) if ratio >= 4]

    assert len(spikes) == 4
    assert all(later - earlier == 6 for earlier, later in zip(spikes, spikes[1:], strict=False))


def test_clusters_per_product_in_a_mixed_item(tmp_path):
    build(tmp_path, other_item=True, count=60, batch_clusters=3, batch_size=8)
    block = block_of(report(tmp_path), "My Activity other")

    total = parse_clusters(block)
    assert total[0] == 60
    scopes = re.findall(r"^CLUSTERS  product (.+?)  RECORDS", block, flags=re.M)
    assert {"Search", "Maps", "Discover", "Ads", "<product 1>"} <= set(scopes)
    parts = [parse_clusters(block, f"product {name}") for name in scopes]
    assert sum(p[0] for p in parts) == 60


def test_cluster_numbers_threshold_is_five_others():
    bucket = activity.Bucket()
    for _ in range(5):
        bucket.add(1, 600)  # five in one minute: not shared with five others
    for _ in range(6):
        bucket.add(1, 700)  # six in one minute: each shares with five others
    bucket.add(2, 60)
    records, distinct, ratios, share, largest = activity.cluster_numbers(bucket)

    assert (records, distinct) == (12, 3)
    assert share == 6 / 12
    assert largest == [6, 5, 1]
    assert ratios[10] == 5.0 and ratios[11] == 6.0 and ratios[1] == 1.0


def test_cluster_numbers_of_an_empty_bucket():
    assert activity.cluster_numbers(activity.Bucket()) == (0, 0, [0.0] * 24, 0.0, [])


def test_clusters_print_numbers_only(tmp_path):
    build(tmp_path, batch_clusters=2)
    text = report(tmp_path)
    part = text.split("CLUSTERS  all items", 1)[1].split("\n\n", 1)[0]

    assert "ZZ" not in part and "http" not in part


# --- 2. duplicates ------------------------------------------------------------------------


def duplicate_numbers(text: str) -> dict[str, int]:
    part = text.split("DUPLICATES  ", 1)[1].split("\n\n", 1)[0]
    found = {}
    for line in part.splitlines()[1:]:
        match = re.match(r"  (.+?)  ([\d,]+)(?:  ([\d,]+))?$", line)
        found[match.group(1)] = int(match.group(2).replace(",", ""))
    return found


@pytest.mark.parametrize("language", ["english", "french", "arabic"])
@pytest.mark.parametrize("zone_form", ["abbrev", "offset", "none"])
def test_duplicates_between_youtube_history_and_my_activity(tmp_path, language, zone_form):
    truth = build(tmp_path, language=language, zone_form=zone_form, count=40, overlap=12)
    found = duplicate_numbers(report(tmp_path))

    assert found["YouTube history records with a match"] == truth.overlap
    assert found["YouTube history records unique"] == 2 * 40 - truth.overlap
    assert found["My Activity YouTube records with a match"] == truth.overlap
    assert found["My Activity YouTube records unique"] == 40 - truth.overlap


def test_no_overlap_means_no_matches(tmp_path):
    build(tmp_path, count=40)
    found = duplicate_numbers(report(tmp_path))

    assert found["YouTube history records with a match"] == 0
    assert found["My Activity YouTube records with a match"] == 0


def test_duplicates_print_no_link_or_title(tmp_path):
    build(tmp_path, overlap=5)
    part = report(tmp_path).split("DUPLICATES  ", 1)[1]

    assert "ZZ" not in part and "http" not in part


def test_duplicates_survive_odd_html(tmp_path):
    truth = build(tmp_path, overlap=7, upper=True, unclosed=True, one_line=True, extra_layer=True)

    assert duplicate_numbers(report(tmp_path))["YouTube history records with a match"] == 7
    assert truth.overlap == 7


def test_no_duplicates_block_without_both_items():
    assert (
        activity.duplicate_lines(activity.ActivityStats(), activity.ActivityStats(), ("a", "b"))
        == []
    )


def key_stats(*records):
    stats = activity.ActivityStats(track_keys=True)
    for text, label, link in records:
        stats.add_record(
            label=label, product=None, dates=[date_shape(text)], has_cell=True, link=link
        )
    return stats


def test_key_needs_time_label_and_link_to_agree():
    when = "Mar 20, 2026, 7:00:00 AM CET"
    base = key_stats((when, "Watched", "https://x/1"))
    same = key_stats((when, "Watched", "https://x/1"))
    other_link = key_stats((when, "Watched", "https://x/2"))
    other_label = key_stats((when, "Searched for", "https://x/1"))
    other_second = key_stats(("Mar 20, 2026, 7:00:01 AM CET", "Watched", "https://x/1"))
    same_instant = key_stats(("Mar 20, 2026, 8:00:00 AM CEST", "Watched", "https://x/1"))

    def matches(a, b):
        return sum(c for k, c in a.keys.items() if k in b.keys)

    assert matches(base, same) == 1
    assert matches(base, other_link) == 0
    assert matches(base, other_label) == 0
    assert matches(base, other_second) == 0
    assert matches(base, same_instant) == 1  # one instant written in two zones


def test_records_without_seconds_cannot_be_compared():
    stats = key_stats(("Mar 20, 2026, 7:00 AM CET", "Watched", None))
    assert not stats.keys and stats.no_key == 1


def test_duplicate_keys_are_kept_only_for_the_two_items(tmp_path):
    build(tmp_path, overlap=3)
    from ayin.takeout.archive import collect
    from ayin.takeout.inspect import scan

    exports, _ = collect([tmp_path])
    findings = scan(exports)
    kept = {key for key, html in findings.html.items() if html.activity.keys}

    assert kept == {("YouTube", "history"), ("My Activity", "YouTube")}


# --- 3. --show-products -----------------------------------------------------------------


def test_unknown_products_print_only_on_request(tmp_path):
    truth = build(tmp_path, other_item=True, count=60)
    hidden = report(tmp_path)
    shown = report(tmp_path, show_products=True)

    assert "ZZProduct" not in hidden and "NOT FOR PASTING" not in hidden
    assert shown.startswith("NOT FOR PASTING")
    block = block_of(shown, "My Activity other")
    names = re.findall(r"  <product \d+>  (ZZProduct\d)  (\d+)", block)
    assert sum(int(c) for _, c in names) == truth.products["My Activity other"]["unknown"]
    assert {n for n, _ in names} == {"ZZProduct0", "ZZProduct1"}


def test_labels_never_print_even_with_the_flag(tmp_path):
    build(tmp_path, other_item=True, unknown_labels=6, count=60, mix_labels=True)
    text = report(tmp_path, show_products=True, show_keys=True)

    assert "ZZVerb" not in text
    assert "<label 1>" in text


def test_the_flag_changes_nothing_else(tmp_path):
    build(tmp_path, other_item=True, count=60)
    plain = report(tmp_path)
    shown = report(tmp_path, show_products=True)
    stripped = re.sub(r"\nUNKNOWN PRODUCT NAMES.*?\n\n", "\n", shown, flags=re.S)
    stripped = stripped.split("\n", 1)[1]

    assert stripped == plain


@pytest.mark.parametrize("language", ["french", "arabic"])
def test_unknown_names_in_other_languages_print_as_written(tmp_path, language):
    build(tmp_path, other_item=True, language=language)
    text = report(tmp_path, show_products=True)

    assert "ZZProduct0" in text


def test_odd_product_names_cannot_break_the_guard(tmp_path):
    record = (
        '<div class="outer"><div class="content-cell body">Used<br>'
        "Mar 20, 2026, 7:00:00 AM CET<br></div>"
        '<div class="content-cell caption"><b>Products:</b><br>'
        "&emsp;Weird (name) 2026-03-04 &amp; co.<br></div></div>"
    )
    page = "<html><body>" + record * 4 + "</body></html>"
    path = write_zip(tmp_path / "t.zip", {"Takeout/My Activity/ZZFolder/MyActivity.html": page})

    text = inspect_takeout([path], show_products=True)
    assert "Weird (name) 2026-03-04 & co." in text
    assert "Weird" not in inspect_takeout([path])


def test_a_real_leak_is_still_refused_with_the_flag(tmp_path, monkeypatch):
    build(tmp_path, other_item=True)
    real = activity.render

    def leaky(stats):
        lines, printed = real(stats)
        return [*lines, "  secretlabelword  1  1.0%"], printed

    monkeypatch.setattr(activity, "render", leaky)
    with pytest.raises(TakeoutError) as caught:
        report(tmp_path, show_products=True)

    assert "secretlabelword" not in str(caught.value)


def test_the_real_cli_flag(tmp_path, monkeypatch, capsys):
    from ayin.cli import main

    build(tmp_path, other_item=True)
    monkeypatch.delenv("AYIN_DATA_DIR", raising=False)

    assert main(["takeout", "inspect", str(tmp_path), "--local-offset", "+01:00"]) == 0
    assert "ZZProduct" not in capsys.readouterr().out
    assert main(["takeout", "inspect", str(tmp_path), "--show-products"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("NOT FOR PASTING") and "ZZProduct0" in out


# --- 4. identity: Profile and Account -----------------------------------------------------


def test_profile_and_account_structure_is_reported(tmp_path):
    truth = build_takeout(tmp_path)
    text = inspect_takeout([tmp_path])

    assert "STRUCTURE  Profile json" in text
    assert "STRUCTURE  Account json" in text
    assert "STRUCTURE  Account csv" in text
    assert "STRUCTURE  Account html" not in text
    assert re.search(r"emails\[\]\.value\s+string\s+1\s+0\s+email-like", text)
    assert (
        f"IDENTITY  file names with an @ sign  Profile 0  Account {truth.at_names}  other 0" in text
    )


def test_identity_values_and_unknown_keys_stay_hidden(tmp_path):
    build_takeout(tmp_path)
    hidden = inspect_takeout([tmp_path])
    shown = inspect_takeout([tmp_path], show_keys=True)

    for word in ("ZZ", "zzuser", "example.com", "customfield", "extracolumn", "phonenumberfield"):
        assert word not in hidden, word
    assert "customfield" in shown and "extracolumn" in shown
    for word in ("ZZ", "zzuser", "example.com"):
        assert word not in shown, word


@pytest.mark.parametrize("style", ["french", "upper"])
def test_profile_and_account_folders_in_other_styles(tmp_path, style):
    build_takeout(tmp_path, style=style)
    text = inspect_takeout([tmp_path])

    assert "STRUCTURE  Profile json" in text and "STRUCTURE  Account json" in text


@pytest.mark.parametrize(
    "profile",
    [
        {},
        [],
        {"emails": []},
        {"emails": [{"value": "a@b.c"}], "extra": {"deeper": {"emails": [{"value": "x@y.z"}]}}},
        [{"name": {"givenName": "Q"}, "emails": [{"value": "a@b.c", "type": "primary"}]}],
        {"NAME": {"GIVENNAME": "Q"}, "Emails": [{"VALUE": "a@b.c"}]},
        {"name": None, "emails": None},
    ],
)
def test_odd_profile_shapes_do_not_break_the_report(tmp_path, profile):
    path = write_zip(tmp_path / "t.zip", {"Takeout/Profile/Profile.json": json.dumps(profile)})
    text = inspect_takeout([path])

    assert "STRUCTURE  Profile json" in text
    assert "a@b.c" not in text and "x@y.z" not in text


def test_many_distinct_keys_in_an_account_file_stay_bounded(tmp_path):
    many = {f"key{n}": f"value{n}" for n in range(500)}
    path = write_zip(tmp_path / "t.zip", {"Takeout/Google Account/Info.json": json.dumps(many)})
    text = inspect_takeout([path])

    assert "key17" not in text and "value17" not in text
    assert "STRUCTURE  Account json" in text


def test_account_without_any_at_sign_counts_zero(tmp_path):
    path = write_zip(tmp_path / "t.zip", {"Takeout/Profile/Profile.json": "{}"})

    assert "IDENTITY  file names with an @ sign  Profile 0  Account 0  other 0" in inspect_takeout(
        [path]
    )


def test_at_sign_in_a_profile_file_name_is_counted_without_the_name(tmp_path):
    path = write_zip(tmp_path / "t.zip", {"Takeout/Profile/someone@example.org.json": "{}"})
    text = inspect_takeout([path])

    assert "Profile 1  Account 0" in text
    assert "someone" not in text and "example.org" not in text


def test_at_sign_elsewhere_counts_as_other(tmp_path):
    path = write_zip(tmp_path / "t.zip", {"Takeout/Drive/a@b.txt": "x"})

    assert "Profile 0  Account 0  other 1" in inspect_takeout([path])

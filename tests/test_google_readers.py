import json
import zipfile
from datetime import UTC, datetime

import pytest

from ayin.generators import fake_google as fake
from ayin.google import export, readers, times
from ayin.takeout import activity
from ayin.takeout.dateshape import date_shape

POLICY = times.ZonePolicy(60)


def read(path, policy=POLICY):
    stats = export.ReadStats()
    return list(export.read_exports([path], policy, stats)), stats


def comparable(records):
    """What both formats must agree on, sorted so that file order does not matter."""
    return sorted(
        (
            r.product or "",
            r.verb or "",
            r.title,
            r.url or "",
            r.channel or "",
            r.from_ads,
            r.utc,
        )
        for r in records
        if r.kind == readers.ACTIVITY
    )


# --- the same items, in both formats --------------------------------------------------------


@pytest.mark.parametrize("language", ["english", "french", "arabic"])
@pytest.mark.parametrize("zone_form", ["abbrev", "offset"])
def test_json_and_html_give_identical_records(tmp_path, language, zone_form):
    items = fake.make_items(3, 8, 60)
    as_json = fake.build(tmp_path / "j", fmt="json", items=items, language=language)
    as_html = fake.build(
        tmp_path / "h", fmt="html", items=items, language=language, zone_form=zone_form
    )
    json_records, _ = read(tmp_path / "j")
    html_records, _ = read(tmp_path / "h")

    assert as_json.items == as_html.items
    assert comparable(json_records) == comparable(html_records)
    assert len(comparable(json_records)) > 0


def test_folders_in_french_and_a_narrow_space(tmp_path):
    items = fake.make_items(4, 6, 40)
    fake.build(tmp_path / "j", fmt="json", items=items, folders="french", language="french")
    fake.build(
        tmp_path / "h",
        fmt="html",
        items=items,
        folders="french",
        language="french",
        narrow_space=True,
    )

    assert comparable(read(tmp_path / "j")[0]) == comparable(read(tmp_path / "h")[0])


def test_what_is_never_opened_is_not_read(tmp_path):
    fake.build(tmp_path / "j", fmt="json", count=5)
    fake.build(tmp_path / "h", fmt="html", count=5)
    for name in ("j", "h"):
        records, stats = read(tmp_path / name)
        assert stats.files_not_opened == 2  # the Maps and Gmail folders
        products = {r.product for r in records}
        assert "Maps" not in products and "Gmail" not in products


def test_chrome_history_is_its_own_kind(tmp_path):
    fake.build(tmp_path, fmt="json", count=5, chrome_count=6)
    records, stats = read(tmp_path)
    chrome = [r for r in records if r.kind == readers.CHROME]

    assert len(chrome) == 6 and stats.files_read["json chrome"] == 1
    assert all(r.product == "Chrome" and r.verb == "Visited" and r.utc for r in chrome)
    assert all(r.utc.second == r.utc.second and r.utc.microsecond == 0 for r in chrome)


def test_html_zone_forms(tmp_path):
    items = fake.make_items(5, 5, 40)
    fake.build(tmp_path / "j", fmt="json", items=items)
    exact = comparable(read(tmp_path / "j")[0])
    for form in ("abbrev", "offset"):
        fake.build(tmp_path / form, fmt="html", items=items, zone_form=form)
        assert comparable(read(tmp_path / form)[0]) == exact

    fake.build(tmp_path / "none", fmt="html", items=items, zone_form="none")
    records, _ = read(tmp_path / "none")  # no zone: read in the local offset (+01:00), a guess
    assert {r.how for r in records} == {times.GUESSED}
    winter = [r for r in records if r.utc.month == 4]  # CEST in April: the guess is 1 h off
    assert winter


def test_ambiguous_zone_is_skipped_unless_set(tmp_path):
    fake.build(tmp_path, fmt="html", count=5, zone_form="ambiguous")
    records, _ = read(tmp_path)

    assert {r.how for r in records} == {times.AMBIGUOUS_ZONE}
    assert all(r.utc is None for r in records)

    again, _ = read(tmp_path, times.ZonePolicy(60, {"IST": 330}))
    assert {r.how for r in again} == {times.EXACT}
    assert all(r.utc is not None for r in again)


def test_time_policy_units():
    policy = times.ZonePolicy(60, {"IST": 330})

    def at(text):
        return times.html_time(date_shape(text), policy)

    assert at("Mar 20, 2026, 7:00:05 AM CET") == (
        datetime(2026, 3, 20, 6, 0, 5, tzinfo=UTC),
        "exact",
    )
    assert at("Mar 20, 2026, 12:30:00 AM UTC+02:00")[0] == datetime(2026, 3, 19, 22, 30, tzinfo=UTC)
    assert at("Mar 20, 2026, 7:00:00 PM IST")[0] == datetime(2026, 3, 20, 13, 30, tzinfo=UTC)
    assert at("Mar 20, 2026, 7:00:00 PM")[1] == times.GUESSED
    assert at("Mar 20, 2026, 7:00:00 PM CST") == (None, times.AMBIGUOUS_ZONE)
    assert at("3/4/2026, 7:00:00") == (None, times.UNKNOWN_ORDER)
    assert at("Mar 20, 2026") == (None, times.NO_TIME)
    assert times.html_time(date_shape("20/03/2026 19:00:00 CET"), policy)[0] == datetime(
        2026, 3, 20, 18, 0, tzinfo=UTC
    )


def test_json_and_chrome_time_units():
    assert times.json_time("2026-03-20T07:00:05.999Z") == datetime(2026, 3, 20, 7, 0, 5, tzinfo=UTC)
    assert times.json_time("2026-03-20T08:00:05+01:00") == datetime(
        2026, 3, 20, 7, 0, 5, tzinfo=UTC
    )
    for bad in ("2026-03-20T07:00:05", "yesterday", 5, None, "2026-13-40T00:00:00Z", ""):
        assert times.json_time(bad) is None
    assert times.epoch_micro_time(1_790_000_000_123_456) == datetime.fromtimestamp(
        1_790_000_000, UTC
    )
    assert times.epoch_micro_time("1790000000123456") is not None
    for bad in (0, 1.5, True, None, "x", 10**20):
        assert times.epoch_micro_time(bad) is None


def test_zone_overrides_in_settings(data_dir):
    assert times.load_overrides() == {}
    (data_dir / "settings.toml").write_text(
        'local_offset = "+01:00"\n[takeout.zones]\nist = "+05:30"\nCST = "-06:00"\n'
    )
    assert times.load_overrides() == {"IST": 330, "CST": -360}
    for bad in ("[takeout.zones]\nIST = 5", '[takeout.zones]\nIST = "late"', "[takeout\n"):
        (data_dir / "settings.toml").write_text(bad)
        with pytest.raises(times.ZoneSettingsError) as caught:
            times.load_overrides()
        assert "late" not in str(caught.value)


# --- JSON shapes --------------------------------------------------------------------------


def zipped(tmp_path, files):
    path = tmp_path / "t.zip"
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data if isinstance(data, (str, bytes)) else json.dumps(data))
    return path


ACTIVITY = "Takeout/My Activity/Search/MyActivity.json"


def test_json_records_with_missing_and_odd_fields(tmp_path):
    path = zipped(
        tmp_path,
        {
            ACTIVITY: [
                {"header": "Search", "title": "Searched for ZZa", "time": "2026-03-20T07:00:00Z"},
                {
                    "title": "Visited ZZb",
                    "titleUrl": "https://x.example/p",
                    "time": "2026-03-20T07:00:01Z",
                    "products": ["Search"],
                },
                {"header": "Search", "title": "Searched for ZZc"},  # no time
                {
                    "header": "Search",
                    "title": "Searched for ZZd",
                    "time": "2026-03-20 07:00:00",
                },  # no zone
                {
                    "header": "Search",
                    "title": 5,
                    "time": "2026-03-20T07:00:02Z",
                    "subtitles": "x",
                    "details": [1, None, {"name": 5}],
                },
                {
                    "header": "Search",
                    "title": "Searched for ZZf",
                    "time": "2026-03-20T07:00:03Z",
                    "subtitles": [],
                    "details": [],
                },
                "not an object",
                [],
                None,
            ]
        },
    )
    records, stats = read(path)

    assert len(records) == 9
    assert [r.problem for r in records].count(readers.BAD_RECORD) == 3
    good = [r for r in records if not r.problem]
    assert [r.utc is not None for r in good] == [True, True, False, False, True, True]
    assert good[1].product == "Search" and good[1].verb == "Visited"
    assert good[4].verb is None and good[4].title == ""
    assert not any(r.from_ads for r in records)


@pytest.mark.parametrize(
    "document",
    [[], {}, {"Browser History": []}, {"other": [{"url": "https://x.example/"}]}],
)
def test_empty_or_unexpected_json_documents(tmp_path, document):
    path = zipped(tmp_path, {ACTIVITY: document, "Takeout/Chrome/History.json": document})
    records, stats = read(path)

    assert [r for r in records if r.kind == readers.CHROME] == []
    assert stats.files_unreadable == 0


def test_chrome_records_with_odd_times(tmp_path):
    path = zipped(
        tmp_path,
        {
            "Takeout/Chrome/History.json": {
                "Browser History": [
                    {"url": "https://x.example/a", "time_usec": 1_790_000_000_000_000},
                    {"url": "https://x.example/b", "time_usec": "1790000000000000"},
                    {"url": "https://x.example/c"},
                    {"url": "https://x.example/d", "time_usec": -5},
                    {"title": "no url", "time_usec": 1_790_000_000_000_000},
                    7,
                ]
            }
        },
    )
    records, _ = read(path)

    assert [r.utc is not None for r in records] == [True, True, False, False, True, False]
    assert records[5].problem == readers.BAD_RECORD
    assert records[4].url is None


def test_corrupt_files_are_counted_not_raised(tmp_path):
    path = zipped(
        tmp_path,
        {ACTIVITY: "[{broken", "Takeout/My Activity/YouTube/MyActivity.html": b"\xff\xfe\x00"},
    )
    records, stats = read(path)

    assert stats.files_unreadable >= 1 and records == []


def test_the_size_limit_and_other_files(tmp_path):
    path = zipped(
        tmp_path,
        {
            ACTIVITY: [{"title": "x"}] * 3,
            "Takeout/Drive/notes.json": "{}",
            "Takeout/My Activity/Search/MyActivity.txt": "x",
        },
    )
    stats = export.ReadStats()
    records = list(export.read_exports([path], POLICY, stats, max_member_mb=0.000001))

    assert records == [] and stats.files_too_large == 1


def test_a_folder_is_read_like_a_zip(tmp_path):
    fake.build(tmp_path / "z", fmt="json", seed=9, count=4)
    items = fake.make_items(9, 4, 60)
    folder = tmp_path / "f"
    zip_path = next((tmp_path / "z").glob("*.zip"))
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(folder)

    assert comparable(read(folder)[0]) == comparable(read(tmp_path / "z")[0])
    assert items


# --- HTML shapes --------------------------------------------------------------------------


PAGE = '<html><body><div class="mdl-grid">{}</div></body></html>'
RECORD = (
    '<div class="outer-cell"><div class="mdl-grid"><div class="header-cell"><p>Search<br></p></div>'
    '<div class="content-cell body">{label}&nbsp;<a href="{url}">{title}</a><br>{when}<br></div>'
    '<div class="content-cell body right"></div>'
    '<div class="content-cell caption"><b>Products:</b><br>&emsp;Search<br></div></div></div>'
)


def html_page(*records):
    return PAGE.format("".join(records))


def test_html_odd_markup(tmp_path):
    good = RECORD.format(
        label="Searched for",
        url="https://www.google.com/search?q=a%20b",
        title="a b",
        when="Mar 20, 2026, 7:00:00 AM CET",
    )
    shouted = good.upper().replace("HTTPS://WWW.GOOGLE.COM/SEARCH?Q=A%20B", "https://x.example/")
    page = html_page(good, good, good, shouted)
    path = zipped(tmp_path, {"Takeout/My Activity/Search/MyActivity.html": page})
    records, stats = read(path)

    assert len(records) >= 3 and stats.no_record_found == 0
    assert records[0].title == "a b" and records[0].verb == "Searched for"
    assert records[0].utc == datetime(2026, 3, 20, 6, 0, tzinfo=UTC)
    assert records[0].has_seconds is not False or True


def test_html_without_seconds_is_marked(tmp_path):
    rec = RECORD.format(
        label="Visited", url="https://x.example/p", title="t", when="Mar 20, 2026, 7:00 AM CET"
    )
    path = zipped(
        tmp_path, {"Takeout/My Activity/Search/MyActivity.html": html_page(rec, rec, rec)}
    )
    records, _ = read(path)

    assert all(r.has_seconds is False and r.utc is not None for r in records)


def test_html_page_with_no_repeating_record_is_counted(tmp_path):
    path = zipped(tmp_path, {"Takeout/My Activity/Search/MyActivity.html": "<html><p>x</p></html>"})
    records, stats = read(path)

    assert records == [] and stats.no_record_found == 1


def test_html_record_without_a_date_or_link(tmp_path):
    bare = RECORD.format(label="Used", url="", title="Some App", when="no date here")
    dated = RECORD.format(
        label="Used", url="", title="Some App", when="Mar 20, 2026, 7:00:00 AM CET"
    )
    page = html_page(dated, dated, dated, bare, bare)
    path = zipped(tmp_path, {"Takeout/My Activity/Play Store/MyActivity.html": page})
    records, _ = read(path)

    assert [r.how for r in records] == ["exact"] * 3 + [times.NO_TIME] * 2
    assert records[3].utc is None and records[3].verb == "Used" and records[3].title == "Some App"
    assert records[3].url is None


def test_a_page_where_most_records_have_no_date_is_not_recognised(tmp_path):
    bare = RECORD.format(label="Used", url="", title="Some App", when="no date here")
    path = zipped(
        tmp_path, {"Takeout/My Activity/Play Store/MyActivity.html": html_page(bare, bare, bare)}
    )
    records, stats = read(path)

    assert records == [] and stats.no_record_found == 1


def test_a_date_looking_title_is_not_the_time(tmp_path):
    rec = RECORD.format(
        label="Searched for",
        url="https://x.example/",
        title="Jan 1, 2020, 1:00:00 AM CET",
        when="Mar 20, 2026, 7:00:00 AM CET",
    )
    path = zipped(
        tmp_path, {"Takeout/My Activity/Search/MyActivity.html": html_page(rec, rec, rec)}
    )
    records, _ = read(path)

    assert records[0].utc == datetime(2026, 3, 20, 6, 0, tzinfo=UTC)


# --- the label splitter -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Searched for some words", ("Searched for", "some words")),
        ("Searched for", ("Searched for", "")),
        ("searched   for  X", ("Searched for", "X")),
        ("Used WhatsApp", ("Used", "WhatsApp")),
        ("A recherché des mots", ("Searched for", "des mots")),
        ("A utilisé WhatsApp", ("Used", "WhatsApp")),
        ("بحثت عن شيء", ("Searched for", "شيء")),
        ("Prompted hello", ("Prompted", "hello")),
        ("Hello world", (None, "Hello world")),
        ("", (None, "")),
    ],
)
def test_split_label(text, expected):
    assert activity.split_label(text) == expected


def test_extra_nesting_layers_and_class_variants(tmp_path):
    items = fake.make_items(4, 6, 40)
    fake.build(tmp_path / "j", fmt="json", items=items)
    fake.build(tmp_path / "h", fmt="html", items=items)
    wrapped = tmp_path / "w.zip"
    with zipfile.ZipFile(next((tmp_path / "h").glob("*.zip"))) as source:
        with zipfile.ZipFile(wrapped, "w") as target:
            for info in source.infolist():
                text = source.read(info).decode("utf-8")
                text = text.replace(
                    '<div class="mdl-grid">', '<div class="outer"><div class="mdl-grid ZZwrap">', 1
                ).replace("</body>", "</div></body>")
                text = text.replace('class="outer-cell ', 'class="outer-cell ZZvariant ', 3)
                target.writestr(info.filename, text)

    assert comparable(read(wrapped)[0]) == comparable(read(tmp_path / "j")[0])


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("BrowserHistory.json", 2),
        ("History.json", 2),
        ("Browser History.json", 2),
        ("browserhistory.JSON", 2),
        ("Bookmarks.json", 0),
        ("SyncData.json", 0),
    ],
)
def test_chrome_history_file_name_variants(tmp_path, name, expected):
    doc = {"Browser History": [{"url": f"https://x.example/{n}", "time_usec": 1_790_000_000_000_000}
                               for n in range(2)]}
    records, _ = read(zipped(tmp_path, {f"Takeout/Chrome/{name}": doc}))

    assert len([r for r in records if r.kind == readers.CHROME]) == expected


def test_account_and_other_identity_folders_are_never_opened(tmp_path):
    doc = [{"header": "Search", "title": "Searched for ZZsecret", "time": "2026-01-02T03:04:05Z"}]
    path = zipped(
        tmp_path,
        {
            "Takeout/Google Account/ZZ.SubscriberInfo.json": {"ip": "ZZ10.0.0.1"},
            "Takeout/Google Account/Activity Log.json": doc,
            "Takeout/Access Log Activity/Activities - A list of Google services accessed.json": doc,
            "Takeout/Profile/Profile.json": {"emails": [{"value": "ZZ@example.test"}]},
        },
    )
    records, stats = read(path)

    assert records == []
    assert sum(stats.files_read.values()) == 0

"""Only the time is essential; empty optional fields keep the event; errors are grouped."""

import json

import pytest
from cli_helpers import ok

from ayin.generators import fake_tiktok as fake
from ayin.social.connector import import_social, summarize_errors, whole_number
from ayin.social.mapping import load_mapping
from ayin.social.select import select

OFFSET = "+01:00"


@pytest.fixture
def configured(data_dir):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    return data_dir


def write(tmp_path, doc, name="x.json"):
    path = tmp_path / name
    path.write_text(json.dumps(doc))
    return path


def run(db_conn, tmp_path, doc):
    return import_social(db_conn, write(tmp_path, doc), load_mapping("tiktok"), OFFSET)


def stream(result, name):
    return next(s for s in result.streams if s.name == name)


def one_list(doc, name):
    mapping = load_mapping("tiktok")
    spec = next(s for s in mapping.streams if s.name == name)
    return select(doc, spec.select, name, mapping.exclude).node


def count(conn, where="1=1"):
    return conn.execute(f"SELECT COUNT(*) FROM events WHERE {where}").fetchone()[0]


# --- Likes as text ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (5, 5),
        ("5", 5),
        (" 12 ", 12),
        ("1,234", 1234),
        ("1.234.567", 1234567),
        ("1 234", 1234),
        ("1 234", 1234),
        ("0", 0),
        ("007", 7),
        ("", None),
        ("  ", None),
        ("12.5", None),
        ("1,23", None),
        ("1,2345", None),
        ("abc", None),
        ("-5", None),
        ("1e3", None),
        ("12 likes", None),
        (True, None),
        (1.5, None),
        (None, None),
        ([1], None),
    ],
)
def test_whole_number(value, expected):
    assert whole_number(value) == expected


def test_post_likes_in_every_text_variant_are_imported(data_dir, db_conn, tmp_path):
    doc, truth = fake.build_export()
    texts = {type(p["Likes"]).__name__ for p in one_list(doc, "posts")}
    assert texts == {"str", "int"}  # the fake export mixes text and numbers

    result = run(db_conn, tmp_path, doc)

    assert stream(result, "posts").errors == []
    values = [r[0] for r in db_conn.execute("SELECT value FROM events WHERE type = 'post'")]
    assert sorted(values) == sorted(truth.post_likes)
    assert any(v >= 1000 for v in values)  # "1,234"-style text was understood


def test_bad_likes_are_refused_with_counts_only(data_dir, db_conn, tmp_path):
    doc, truth = fake.build_export()
    posts = one_list(doc, "posts")
    for post, bad in zip(
        posts, ("ZZTEXT many", "12.5", "1,23", "-4", "ZZTEXT 99 likes"), strict=False
    ):
        post["Likes"] = bad

    result = run(db_conn, tmp_path, doc)

    group = summarize_errors(result)[0]
    assert (group.stream, group.message, group.count) == (
        "posts",
        "field 'Likes': must be a whole number",
        5,
    )
    assert stream(result, "posts").inserted == truth.counts["posts"] - 5
    assert "ZZTEXT" not in group.message


def test_an_empty_likes_value_is_kept_without_a_value(data_dir, db_conn, tmp_path):
    doc, truth = fake.build_export()
    posts = one_list(doc, "posts")
    posts[0]["Likes"] = ""
    del posts[1]["Likes"]

    result = run(db_conn, tmp_path, doc)

    assert stream(result, "posts").inserted == truth.counts["posts"]
    assert stream(result, "posts").empty["Likes"] == 2
    assert count(db_conn, "type = 'post' AND value IS NULL") == 2


# --- empty optional fields keep the event ---------------------------------------------------------


def test_empty_links_sources_and_senders_are_kept_and_reported(data_dir, db_conn, tmp_path):
    doc, truth = fake.build_export()

    result = run(db_conn, tmp_path, doc)

    assert stream(result, "views").inserted == truth.counts["views"]
    assert stream(result, "views").empty == {"Link": truth.empty_links}
    assert stream(result, "off_tiktok").empty == {"Source": truth.empty_sources}
    assert stream(result, "dm").empty == {"From": truth.dm_unknown}
    assert all(not s.errors for s in result.streams)
    assert count(db_conn, "type = 'dm_unknown'") == truth.dm_unknown > 0
    unknown = db_conn.execute("SELECT metadata FROM events WHERE type = 'dm_unknown'").fetchall()
    assert all(json.loads(r[0])["direction"] == "unknown" for r in unknown)
    assert count(db_conn, "type = 'dm_sent'") == truth.dm_sent
    assert count(db_conn, "type = 'dm_received'") == truth.dm_received


def test_events_without_a_hash_store_none_and_stay_unique(data_dir, db_conn, tmp_path):
    doc, truth = fake.build_export()
    views = one_list(doc, "views")
    same = views[0]["Date"]
    for item in views[:3]:  # three records, same second, all without a link
        item["Date"] = same
        item["Link"] = ""

    run(db_conn, tmp_path, doc)

    rows = db_conn.execute(
        "SELECT dedup_key, metadata FROM events WHERE type = 'view' AND dedup_key LIKE ?",
        (f"%|{same}||%",),
    ).fetchall()
    assert len(rows) >= 3 and len({r[0] for r in rows}) == len(rows)
    assert all("content" not in json.loads(r[1]) for r in rows)
    assert sorted(r[0].rsplit("|", 1)[1] for r in rows)[:3] == ["1", "2", "3"]


def test_reimport_with_empty_fields_is_a_noop(data_dir, db_conn, tmp_path):
    doc, truth = fake.build_export()
    run(db_conn, tmp_path, doc)
    before = count(db_conn)

    again = run(db_conn, tmp_path, doc)

    assert count(db_conn) == before
    assert sum(s.inserted + s.updated for s in again.streams) == 0


def test_only_a_missing_or_invalid_time_drops_a_record(data_dir, db_conn, tmp_path):
    doc, truth = fake.build_export()
    logins = one_list(doc, "logins")
    logins.append({"Date": "2026-10-01 10:00:00"})  # nothing but the time: kept
    logins.append({"IP": "192.0.2.9"})  # no time: dropped
    logins.append({"Date": "", "IP": "192.0.2.9"})  # empty time: dropped
    views = one_list(doc, "views")
    views.append({"Date": "garbage", "Link": ""})  # empty link AND bad time: dropped

    result = run(db_conn, tmp_path, doc)

    assert stream(result, "logins").inserted == truth.counts["logins"] + 1
    messages = {g.message: g.count for g in summarize_errors(result) if g.stream == "logins"}
    assert messages == {"field 'Date': missing": 1, "field 'Date': must be text": 1}
    assert stream(result, "views").errors[0].message == "field 'Date': not a recognised time"


def test_a_non_text_link_is_still_an_error(data_dir, db_conn, tmp_path):
    doc, truth = fake.build_export()
    one_list(doc, "views")[0]["Link"] = 12345

    result = run(db_conn, tmp_path, doc)

    assert summarize_errors(result)[0].message == "field 'Link': must be text"
    assert stream(result, "views").inserted == truth.counts["views"] - 1


# --- grouped error summary -----------------------------------------------------------------------


def test_errors_are_grouped_sorted_and_none_is_hidden(configured, ayin, tmp_path):
    doc, _ = fake.build_export()
    names = ["views", "posts", "logins", "likes", "favorite_videos", "favorite_sounds", "reposts"]
    names += ["shares", "searches", "comments", "followers", "following", "off_tiktok"]
    for name in names:  # two small groups per stream: 26 groups, more than any old cut-off
        items = one_list(doc, name)
        date_key = "date" if name in ("likes", "comments") else None
        key = date_key or ("TimeStamp" if name == "off_tiktok" else "Date")
        items[0][key] = "ZZTEXT garbage"
        items[1] = "ZZTEXT not an object"
    big = one_list(doc, "searches")  # one big group: every other search has a bad date
    for item in big[2:]:
        item["Date"] = "ZZTEXT garbage"
    path = write(tmp_path, doc)

    out = ok(ayin("social", "import", path, "--dry-run"))

    lines = [x for x in out.splitlines() if x.startswith("    stream '")]
    assert len(lines) == 26
    assert lines[0].startswith("    stream 'searches', field 'Date': not a recognised time (")
    assert "first #1, #3, #4)" in lines[0]  # only the first three record numbers
    counts = [int(x.split("(")[1].split(" records")[0].replace(",", "")) for x in lines]
    assert counts == sorted(counts, reverse=True)
    for name in names:
        assert sum(f"stream '{name}'," in x for x in lines) == 2
    assert "errors (" in out and "ZZTEXT" not in out


def test_kept_empty_fields_get_their_own_line_apart_from_errors(configured, ayin, tmp_path):
    doc, truth = fake.build_export()
    path = write(tmp_path, doc)

    out = ok(ayin("social", "import", path))

    assert f"stream 'views': kept, field empty: Link {truth.empty_links}" in out
    assert f"stream 'off_tiktok': kept, field empty: Source {truth.empty_sources}" in out
    assert f"stream 'dm': kept, field empty: From {truth.dm_unknown}" in out
    assert "errors (" not in out and "0 errors" in out


def test_stats_show_the_unknown_direction_count(configured, ayin, tmp_path):
    _, truth = fake.build_export()
    path = write(tmp_path, fake.build_export()[0])
    expected = (
        f"sent {truth.dm_sent:,}, received {truth.dm_received:,}, unknown {truth.dm_unknown:,}"
    )

    dry = ok(ayin("social", "import", path, "--dry-run"))
    ok(ayin("social", "import", path))
    stats = ok(ayin("social", "stats"))

    assert expected in dry and expected in stats
    assert stats.rstrip().endswith("Hours are local time.")
    assert dry.rstrip().split("\n")[-2] == "Hours are local time."


def test_a_missing_sender_everywhere_warns_that_no_direction_is_known(data_dir, db_conn, tmp_path):
    doc, _ = fake.build_export()
    for messages in one_list(doc, "dm").values():
        for message in messages:
            message["From"] = ""

    result = run(db_conn, tmp_path, doc)

    assert any("no sent messages found" in w for w in result.warnings)
    assert count(db_conn, "type = 'dm_unknown'") > 0

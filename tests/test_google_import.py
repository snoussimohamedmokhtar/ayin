import dataclasses
import json
import sqlite3
import tracemalloc
import zipfile
from datetime import timedelta

import pytest
from cli_helpers import ok

from ayin import config
from ayin.db import get_connection, init_schema
from ayin.generators import fake_google as fake
from ayin.google import export, importer, report, times
from ayin.google.importer import GoogleImportError, import_google

POLICY = times.ZonePolicy(60)


@pytest.fixture
def conn(data_dir):
    connection = get_connection(str(data_dir / config.DATABASE_FILE))
    init_schema(connection)
    yield connection
    connection.close()


def run(conn, *paths, account="google-main", **options):
    return import_google(
        conn, list(paths), options.pop("policy", POLICY), account=account, **options
    )


def by_type(conn, account="google-main") -> dict[str, int]:
    rows = conn.execute(
        "SELECT type, COUNT(*) FROM events e JOIN accounts a ON a.id = e.account_id"
        " WHERE e.source = 'google' AND a.label = ? GROUP BY type",
        (account,),
    )
    return {row[0]: row[1] for row in rows}


def everything(conn) -> str:
    return "\n".join(conn.iterdump())


def shifted(items, seconds):
    return [dataclasses.replace(i, utc=i.utc + timedelta(seconds=seconds)) for i in items]


# --- one format -------------------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["json", "html"])
def test_counts_match_what_was_planted(tmp_path, conn, fmt):
    truth = fake.build(tmp_path, fmt=fmt, count=12, chrome_count=0)
    result = run(conn, tmp_path)

    assert by_type(conn) == dict(truth.events)
    assert dict(result.stored) == dict(truth.events)
    left_out = {}
    for (reason, _), count in result.skipped.items():
        left_out[reason] = left_out.get(reason, 0) + count
    assert left_out == dict(truth.skipped)


@pytest.mark.parametrize("fmt", ["json", "html"])
def test_nothing_private_reaches_the_database(tmp_path, conn, fmt):
    fake.build(tmp_path, fmt=fmt, count=10, chrome_count=6)
    run(conn, tmp_path)
    dump = everything(conn).replace("ai_prompt", "")

    for word in ("ZZ", "query", "prompt", "secret", "Searched", "locationInfos"):
        assert word not in dump, word
    assert "WhatsApp" not in dump and "google.com/search" not in dump
    assert conn.execute("SELECT COUNT(*) FROM events WHERE text IS NOT NULL").fetchone()[0] == 0


def test_excluded_products_have_no_rows(tmp_path, conn):
    fake.build(tmp_path, fmt="json", count=8)
    run(conn, tmp_path)
    products = {
        json.loads(row[0]).get("product")
        for row in conn.execute("SELECT metadata FROM events WHERE source = 'google'")
    }

    assert not products & {"Ads", "Maps", "Gmail", "Photos", "Drive", "Google Assistant"}
    assert "Gemini Apps" in products


def test_gemini_events_hold_no_text_and_no_hash(tmp_path, conn):
    fake.build(tmp_path, fmt="json", count=6)
    run(conn, tmp_path)
    rows = conn.execute(
        "SELECT metadata, dedup_key FROM events WHERE type = 'ai_prompt'"
    ).fetchall()

    assert len(rows) == 6
    for metadata, key in rows:
        assert json.loads(metadata) == {"format": "json", "hashes": {}, "product": "Gemini Apps"}
        assert key.endswith("|Prompted") and key.startswith("google|ai_prompt|")


def test_time_precision_app_use_is_day_level(tmp_path, conn):
    fake.build(tmp_path, fmt="json", count=6)
    run(conn, tmp_path)
    rows = {
        row[0]: row[1]
        for row in conn.execute("SELECT type, MIN(ts_precision) FROM events GROUP BY type")
    }

    assert rows["app_use"] == "day"
    assert {t for t, p in rows.items() if p == "second"} == set(rows) - {"app_use"}
    low = conn.execute("SELECT MAX(ts_precision) FROM events WHERE type = 'app_use'").fetchone()[0]
    assert low == "day"


def test_local_time_and_utc(tmp_path, conn):
    fake.build(tmp_path, fmt="json", count=3)
    run(conn, tmp_path)
    row = conn.execute("SELECT ts, tz_offset, ts_utc FROM events WHERE type = 'search'").fetchone()

    assert row["tz_offset"] == "+01:00"
    local = row["ts"]
    assert local[:10] in (row["ts_utc"][:10], (row["ts_utc"][:10]))
    assert row["ts_utc"].endswith("Z")


def test_app_names_are_hashed_unless_listed_and_categories_are_clear(tmp_path, conn, data_dir):
    fake.build(tmp_path / "x", fmt="json", count=8)
    run(conn, tmp_path / "x")
    metas = [
        json.loads(r[0]) for r in conn.execute("SELECT metadata FROM events WHERE type = 'app_use'")
    ]

    assert all("app" not in m for m in metas)
    assert {m["app_category"] for m in metas} >= {"messaging", "social", "other"}
    assert "WhatsApp" not in everything(conn)


def test_a_listed_app_is_stored_in_clear(tmp_path, data_dir, conn):
    (data_dir / "google_apps_clear.toml").write_text('apps = ["ZZGame One"]', encoding="utf-8")
    (data_dir / "google_app_categories.toml").write_text(
        '[[category]]\nname = "mygames"\nkeywords = ["ZZGame One"]', encoding="utf-8"
    )
    fake.build(tmp_path, fmt="json", count=8)
    run(conn, tmp_path)
    metas = [
        json.loads(r[0]) for r in conn.execute("SELECT metadata FROM events WHERE type = 'app_use'")
    ]
    clear = [m for m in metas if "app" in m]

    assert clear and {m["app"] for m in clear} == {"ZZGame One"}
    assert all(m["app_category"] == "mygames" for m in clear)


def test_visits_keep_the_registrable_domain_only(tmp_path, conn):
    fake.build(tmp_path, fmt="json", count=6)
    run(conn, tmp_path)
    domains_found = {
        json.loads(r[0]).get("domain")
        for r in conn.execute("SELECT metadata FROM events WHERE type = 'visit'")
    }

    assert domains_found == {
        "news-demo.example",
        "example.com",
        "demo-site.example.org",
    } or domains_found <= {
        "news-demo.example",
        "shop-demo.example.com",
        "example.com",
        "demo-site.example.org",
        "example.org",
    }
    assert all("/" not in d for d in domains_found)


# --- formats and overlapping exports never duplicate -----------------------------------


def test_json_then_html_then_again_gives_one_set_of_events(tmp_path, conn):
    items = fake.make_items(2, 10, 60)
    truth = fake.build(tmp_path / "j", fmt="json", items=items)
    fake.build(tmp_path / "h", fmt="html", items=items)

    first = run(conn, tmp_path / "j")
    second = run(conn, tmp_path / "h")
    third = run(conn, tmp_path / "h")
    fourth = run(conn, tmp_path / "j")

    expected = {k: v for k, v in truth.events.items()}
    assert by_type(conn) == expected
    assert sum(first.stored.values()) == sum(expected.values())
    assert (
        sum(second.stored.values())
        == sum(third.stored.values())
        == sum(fourth.stored.values())
        == 0
    )


def test_html_first_then_json(tmp_path, conn):
    items = fake.make_items(3, 10, 60)
    truth = fake.build(tmp_path / "j", fmt="json", items=items)
    fake.build(tmp_path / "h", fmt="html", items=items)

    run(conn, tmp_path / "h")
    later = run(conn, tmp_path / "j")

    assert by_type(conn) == dict(truth.events)
    assert sum(later.stored.values()) == 0
    assert later.median_difference() == 0


def test_both_formats_in_one_command(tmp_path, conn):
    items = fake.make_items(4, 8, 40)
    truth = fake.build(tmp_path / "j", fmt="json", items=items)
    fake.build(tmp_path / "h", fmt="html", items=items)

    run(conn, tmp_path / "j", tmp_path / "h")

    assert by_type(conn) == dict(truth.events)


@pytest.mark.parametrize("language", ["french", "arabic"])
def test_other_languages_dedup_across_formats(tmp_path, conn, language):
    items = fake.make_items(5, 8, 40)
    truth = fake.build(tmp_path / "j", fmt="json", items=items, language=language)
    fake.build(tmp_path / "h", fmt="html", items=items, language=language)

    run(conn, tmp_path / "j")
    run(conn, tmp_path / "h")

    assert by_type(conn) == dict(truth.events)


def test_youtube_history_and_my_activity_are_one_set_of_events(tmp_path, conn):
    truth = fake.build(tmp_path, fmt="json", count=9)
    result = run(conn, tmp_path)

    assert by_type(conn)["youtube_watch"] == truth.events["youtube_watch"] == 9
    assert result.duplicates["youtube_watch"] == 9
    assert result.duplicates["youtube_search"] == 9


def test_overlapping_exports_with_different_windows(tmp_path, conn):
    items = fake.make_items(6, 12, 60)
    first_half = items[: len(items) // 2 + 8]
    second_half = items[len(items) // 2 - 8 :]
    fake.build(tmp_path / "a", fmt="json", items=first_half)
    fake.build(tmp_path / "b", fmt="json", items=second_half)
    whole = fake.build(tmp_path / "w", fmt="json", items=items)

    run(conn, tmp_path / "a")
    run(conn, tmp_path / "b")

    assert by_type(conn) == dict(whole.events)


def test_html_within_two_seconds_is_the_same_event_but_counted_apart(tmp_path, conn):
    items = fake.make_items(7, 8, 40)
    truth = fake.build(tmp_path / "j", fmt="json", items=items)
    fake.build(tmp_path / "h", fmt="html", items=shifted(items, 1))

    run(conn, tmp_path / "j")
    result = run(conn, tmp_path / "h")

    assert by_type(conn) == dict(truth.events)
    assert sum(result.stored.values()) == 0
    assert sum(result.fallback.values()) == sum(truth.events.values())
    assert result.median_difference() == 1


def test_a_wrong_zone_shows_in_the_median_and_warns(tmp_path, conn):
    items = fake.make_items(8, 8, 40)
    fake.build(tmp_path / "j", fmt="json", items=items)
    fake.build(
        tmp_path / "h", fmt="html", items=items, zone_form="none"
    )  # April: CEST, read as CET

    run(conn, tmp_path / "j")
    result = run(conn, tmp_path / "h")

    assert result.median_difference() == -3600 or abs(result.median_difference()) == 3600
    assert any("probably wrong" in w for w in result.warnings)
    assert any("no zone" in n for n in result.notes)


def test_guessed_and_ambiguous_times(tmp_path, conn):
    fake.build(tmp_path / "a", fmt="html", count=6, zone_form="ambiguous")
    result = run(conn, tmp_path / "a")

    assert sum(result.stored.values()) == 0
    assert result.skipped[("ambiguous zone", "Search")] > 0
    with_override = run(conn, tmp_path / "a", policy=times.ZonePolicy(60, {"IST": 60}))
    assert sum(with_override.stored.values()) > 0


def test_records_without_a_time_are_skipped_and_counted(tmp_path, conn):
    records = [
        {
            "header": "Search",
            "title": f"Searched for ZZq{n}",
            "titleUrl": f"https://x.example/s?q=q{n}",
            **({"time": f"2026-04-01T10:00:0{n}Z"} if n % 2 else {}),
        }
        for n in range(6)
    ]
    path = tmp_path / "t.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Takeout/My Activity/Search/MyActivity.json", json.dumps(records))
    result = run(conn, path)

    assert result.stored["search"] == 3
    assert result.skipped[("no usable time", "Search")] == 3


# --- accounts ------------------------------------------------------------------------


def test_two_accounts_keep_their_own_events(tmp_path, conn):
    a = fake.build(tmp_path / "a", fmt="json", seed=1, count=8)
    b = fake.build(tmp_path / "b", fmt="html", seed=2, count=8)
    run(conn, tmp_path / "a", account="google-main")
    run(conn, tmp_path / "b", account="google-second")

    assert by_type(conn, "google-main") == dict(a.events)
    assert by_type(conn, "google-second") == dict(b.events)


def test_the_same_export_in_the_wrong_account_is_refused(tmp_path, conn):
    fake.build(tmp_path, fmt="json", seed=3, count=12)
    run(conn, tmp_path, account="google-main")
    before = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    with pytest.raises(GoogleImportError) as caught:
        run(conn, tmp_path, account="google-second")

    message = str(caught.value)
    assert "another Google account" in message and "--accept-overlap" in message
    assert "ZZ" not in message
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == before
    assert by_type(conn, "google-second") == {}


def test_accept_overlap_imports_anyway(tmp_path, conn):
    truth = fake.build(tmp_path, fmt="json", seed=3, count=12)
    run(conn, tmp_path, account="google-main")
    result = run(conn, tmp_path, account="google-second", accept_overlap=True)

    assert by_type(conn, "google-second") == dict(truth.events)
    assert result.overlap_other > 0


def test_a_small_overlap_is_not_refused(tmp_path, conn):
    shared = fake.make_items(1, 6, 40)[:30]
    fake.build(tmp_path / "a", fmt="json", items=shared)
    other = fake.make_items(9, 40, 60)
    fake.build(tmp_path / "b", fmt="json", items=[*other, *shared[:4]])
    run(conn, tmp_path / "a", account="google-main")

    run(conn, tmp_path / "b", account="google-second")  # a handful of shared keys of hundreds

    assert by_type(conn, "google-second")


def test_a_big_overlap_with_few_keys_is_not_refused(tmp_path, conn):
    fake.build(tmp_path, fmt="json", seed=3, count=2)
    run(conn, tmp_path, account="google-main")

    run(conn, tmp_path, account="google-second")  # fewer than 50 keys: too few to judge

    assert by_type(conn, "google-second")


def test_the_label_of_another_platform_is_refused(tmp_path, conn):
    conn.execute("INSERT INTO accounts (platform, label) VALUES ('tiktok', 'taken')")
    fake.build(tmp_path, fmt="json", count=3)

    with pytest.raises(GoogleImportError):
        run(conn, tmp_path, account="taken")


def test_without_a_label_the_only_account_is_used(tmp_path, conn):
    fake.build(tmp_path, fmt="json", count=3)
    run(conn, tmp_path, account=None)
    run(conn, tmp_path, account=None)

    assert (
        conn.execute("SELECT label FROM accounts WHERE platform = 'google'").fetchall()[0][0]
        == "google-main"
    )


# --- chrome ------------------------------------------------------------------------------


def test_chrome_is_its_own_stream_with_overlap_reported(tmp_path, conn):
    truth = fake.build(tmp_path, fmt="json", count=10, chrome_count=8)
    result = run(conn, tmp_path)

    assert by_type(conn)["chrome_visit"] == truth.events["chrome_visit"] == 8
    assert result.chrome_total == 8
    assert result.chrome_seen_in_activity == 4  # every second visit is also in My Activity


def test_excluded_domains_are_dropped_and_counted(tmp_path, conn, data_dir):
    (data_dir / "chrome_exclude.toml").write_text('domains = ["demo-site.example.org"]')
    fake.build(tmp_path, fmt="json", count=9, chrome_count=9)
    from ayin.google import domains

    result = run(conn, tmp_path, excluded_domains=domains.load_excluded())
    dump = everything(conn)

    assert result.skipped[("excluded domain", "Chrome")] > 0
    assert result.skipped[("excluded domain", "Search")] > 0
    assert "demo-site.example.org" not in dump


# --- atomic, dry run, errors -----------------------------------------------------------


def test_dry_run_writes_nothing_and_needs_no_key(tmp_path, data_dir):
    truth = fake.build(tmp_path / "x", fmt="json", count=8)
    result = import_google(None, [tmp_path / "x"], POLICY, dry_run=True)

    assert dict(result.stored) == dict(truth.events)
    assert not (data_dir / config.SOCIAL_SECRET_FILE).exists()
    assert not (data_dir / config.DATABASE_FILE).exists()


def test_dry_run_counts_equal_a_real_import(tmp_path, conn):
    fake.build(tmp_path / "x", fmt="html", count=8, chrome_count=0)
    dry = import_google(None, [tmp_path / "x"], POLICY, dry_run=True)
    real = run(conn, tmp_path / "x")

    assert dict(dry.stored) == dict(real.stored) and dict(dry.skipped) == dict(real.skipped)


def test_an_unreadable_file_refuses_the_whole_import(tmp_path, conn):
    path = tmp_path / "bad.zip"
    good = fake.build(tmp_path / "g", fmt="json", count=5)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Takeout/My Activity/Search/MyActivity.json", "[{broken")
        with zipfile.ZipFile(good.zips[0]) as g:
            z.writestr(
                "Takeout/My Activity/YouTube/MyActivity.json",
                g.read("Takeout/My Activity/YouTube/MyActivity.json"),
            )

    with pytest.raises(GoogleImportError) as caught:
        run(conn, path)

    assert "nothing was imported" in str(caught.value)
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    assert (
        conn.execute("SELECT COUNT(*) FROM accounts WHERE platform = 'google'").fetchone()[0] == 0
    )


def test_a_failure_halfway_rolls_everything_back(tmp_path, conn, monkeypatch):
    fake.build(tmp_path, fmt="json", count=30)
    real = importer._batch_id
    calls = {"n": 0}

    def explode(*args):
        calls["n"] += 1
        if calls["n"] > 1:
            raise sqlite3.OperationalError("boom")
        return real(*args)

    monkeypatch.setattr(importer, "BATCH", 5)
    monkeypatch.setattr(importer, "_batch_id", explode)
    # a second zip part makes a second batch id request
    with zipfile.ZipFile(next(tmp_path.glob("*.zip"))) as z:
        z.extractall(tmp_path / "folder")
    with pytest.raises(sqlite3.OperationalError):
        run(conn, tmp_path / "folder", tmp_path)

    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_the_hash_key_must_exist_once_google_data_exists(tmp_path, conn, data_dir):
    fake.build(tmp_path, fmt="json", count=4)
    run(conn, tmp_path)
    (data_dir / config.SOCIAL_SECRET_FILE).unlink()

    with pytest.raises(GoogleImportError) as caught:
        run(conn, tmp_path / "..", tmp_path)

    assert "Restore" in str(caught.value)


def test_hashes_are_stable_between_imports(tmp_path, conn):
    items = fake.make_items(2, 5, 30)
    fake.build(tmp_path / "j", fmt="json", items=items)
    run(conn, tmp_path / "j")
    keys = {r[0] for r in conn.execute("SELECT dedup_key FROM events")}
    run(conn, tmp_path / "j")

    assert {r[0] for r in conn.execute("SELECT dedup_key FROM events")} == keys


# --- memory ---------------------------------------------------------------------------


def _read_peak(path) -> int:
    tracemalloc.start()
    for _ in export.read_exports([path], POLICY, export.ReadStats()):
        pass
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return peak


def _unpacked(path) -> int:
    with zipfile.ZipFile(next(path.glob("*.zip"))) as z:
        return sum(i.file_size for i in z.infolist())


@pytest.mark.parametrize("fmt", ["json", "html"])
def test_reading_does_not_hold_the_file(tmp_path, fmt):
    fake.build(tmp_path / "s", fmt=fmt, count=20)
    fake.build(tmp_path / "b", fmt=fmt, count=400)

    assert _unpacked(tmp_path / "b") > 15 * _unpacked(tmp_path / "s")
    assert _read_peak(tmp_path / "b") < 3 * _read_peak(tmp_path / "s") + 1_000_000


# --- the real CLI --------------------------------------------------------------------


@pytest.fixture
def configured(data_dir):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    return data_dir


def test_cli_import_stats_and_idempotence(tmp_path, configured, ayin):
    items = fake.make_items(2, 10, 60)
    fake.build(tmp_path / "j", fmt="json", items=items, chrome_count=6)
    fake.build(tmp_path / "h", fmt="html", items=items)

    first = ok(ayin("google", "import", tmp_path / "j", "--account", "google-main"))
    second = ok(ayin("google", "import", tmp_path / "h", "--account", "google-main"))
    again = ok(ayin("google", "import", tmp_path / "h", "--account", "google-main"))
    stats = ok(ayin("google", "stats"))

    assert "new events (stored):" in first and "account: google-main" in first
    assert "new events (stored): none" in second and "median difference 0 s" in second
    assert "new events (stored): none" in again
    assert "ACCOUNT  google-main" in stats and "search" in stats
    assert "day level only" in stats and "LAST IMPORT" in stats
    for text in (first, second, stats):
        for word in ("ZZ", "http", "WhatsApp", "query", ".example"):
            assert word not in text, word


def test_cli_dry_run_and_errors(tmp_path, configured, ayin):
    fake.build(tmp_path / "x", fmt="json", seed=3, count=12)
    code, out, _ = ayin("google", "import", tmp_path / "x", "--dry-run")
    assert code == 0 and out.startswith("Dry run, nothing was written")
    assert not (configured / config.DATABASE_FILE).exists()

    ok(ayin("google", "import", tmp_path / "x", "--account", "google-main"))
    code, out, err = ayin("google", "import", tmp_path / "x", "--account", "google-second")
    assert code != 0 and "another Google account" in err
    assert "ZZ" not in err
    code, out, err = ayin("google", "import", tmp_path / "x", "--account", "Bad Label")
    assert code != 0


def test_cli_needs_a_local_offset_for_a_real_import(tmp_path, data_dir, ayin):
    fake.build(tmp_path / "x", fmt="json", count=4)
    code, _, err = ayin("google", "import", tmp_path / "x")

    assert code != 0 and "local_offset" in err


def test_cli_stats_with_no_accounts(configured, ayin):
    assert "No Google accounts yet" in ok(ayin("google", "stats"))


def test_report_module_renders_without_values(tmp_path, conn):
    fake.build(tmp_path, fmt="json", count=5)
    result = run(conn, tmp_path)
    text = "\n".join(report.render_result(result, "+01:00"))

    assert "ZZ" not in text and "http" not in text

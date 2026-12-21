from datetime import timedelta

import pytest
from cli_helpers import ok

from ayin import config
from ayin.db import get_connection, init_schema
from ayin.generators import fake_google as fake
from ayin.google import labels, report, times
from ayin.google.importer import GoogleImportError, import_google
from ayin.takeout.archive import TakeoutError
from ayin.takeout.inspect import inspect_takeout

POLICY = times.ZonePolicy(60)
INVENTED = {
    "Zorbed": "searched",
    "Glimmed": "watched",
    "Blorped": "used",
    "Plinked": "viewed",
    "Wandered into": "visited",
    "Whispered to": "prompted",
}


@pytest.fixture
def conn(data_dir):
    connection = get_connection(str(data_dir / config.DATABASE_FILE))
    init_schema(connection)
    yield connection
    connection.close()


def run(conn, path, **options):
    return import_google(conn, [path], POLICY, account="google-main", **options)


def stored_types(conn):
    return {
        row[0]: row[1] for row in conn.execute("SELECT type, COUNT(*) FROM events GROUP BY type")
    }


# --- the loader --------------------------------------------------------------------------


def test_loader_reads_phrases_and_words():
    found = labels.load_text('[labels]\n"A phrase" = "Searched"\n"x y" = "ignore"\n')
    assert found == {"A phrase": "searched", "x y": "ignore"}


@pytest.mark.parametrize(
    "text",
    [
        "[labels\n",
        '[labels]\n"ZZsecret phrase" = "teleport"\n',
        '[labels]\n"ZZsecret phrase" = 3\n',
        '[other]\na = "used"\n',
        'labels = "used"\n',
        '[labels]\n"  " = "used"\n',
    ],
)
def test_loader_refuses_bad_files_without_quoting_them(text):
    with pytest.raises(labels.LabelsError) as caught:
        labels.load_text(text)
    assert "ZZ" not in str(caught.value) and "teleport" not in str(caught.value)


def test_no_file_means_no_phrases(data_dir):
    assert labels.load() == {}


# --- a made-up wording, in both formats ----------------------------------------------------


@pytest.mark.parametrize("fmt", ["json", "html"])
def test_invented_wording_is_refused_then_accepted_with_the_labels(tmp_path, conn, fmt):
    truth = fake.build(tmp_path / "x", fmt=fmt, language="invented", count=12)

    with pytest.raises(GoogleImportError) as caught:
        run(conn, tmp_path / "x")
    assert "not recognised" in str(caught.value) and "ZZ" not in str(caught.value)
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0

    result = run(conn, tmp_path / "x", labels=INVENTED)
    assert dict(result.stored) == dict(truth.events)
    assert result.unknown_verb < result.included_records * 0.2


@pytest.mark.parametrize("fmt", ["json", "html"])
def test_invented_wording_with_the_flag_stores_nothing_but_warns(tmp_path, conn, fmt):
    fake.build(tmp_path / "x", fmt=fmt, language="invented", count=12)
    result = run(conn, tmp_path / "x", accept_unknown_verbs=True)

    assert sum(result.stored.values()) == 0
    assert any("unrecognised" in w and "accepted" in w for w in result.warnings)


def test_dry_run_only_warns(tmp_path):
    fake.build(tmp_path / "x", fmt="json", language="invented", count=12)
    result = import_google(None, [tmp_path / "x"], POLICY, dry_run=True)
    text = "\n".join(report.render_result(result, "+01:00"))

    assert any("would refuse" in w for w in result.warnings)
    assert "warning:" in text and "ZZ" not in text


def test_english_data_stays_under_the_limit(tmp_path, conn):
    fake.build(tmp_path / "x", fmt="json", count=12, extras=True)
    result = run(conn, tmp_path / "x")
    assert result.unknown_verb and result.unknown_verb / result.included_records < 0.2


@pytest.mark.parametrize(("unknown", "refused"), [(20, False), (21, True)])
def test_the_limit_is_more_than_twenty_percent(tmp_path, conn, unknown, refused):
    items = [
        fake.Item("Search", "search", f"ZZq {n}", None, None, fake.BASE + timedelta(seconds=n))
        for n in range(100 - unknown)
    ] + [
        fake.Item(
            "Search", "unknown", f"ZZu {n}", None, None, fake.BASE + timedelta(days=1, seconds=n)
        )
        for n in range(unknown)
    ]
    fake.build(tmp_path / "x", fmt="json", items=items)
    if refused:
        with pytest.raises(GoogleImportError):
            run(conn, tmp_path / "x")
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    else:
        assert run(conn, tmp_path / "x").stored["search"] == 100 - unknown


def test_ignored_phrases_are_recognised_and_left_out(tmp_path, conn):
    truth = fake.build(tmp_path / "x", fmt="json", language="invented", count=10)
    mapping = {**INVENTED, "Plinked": "ignore", "Glimmed": "ignore"}
    result = run(conn, tmp_path / "x", labels=mapping)

    assert result.stored["youtube_watch"] == 0
    assert result.stored["search"] == truth.events["search"]
    assert sum(n for (reason, _), n in result.skipped.items() if reason == "ignored label") > 0
    assert result.unknown_verb < result.included_records * 0.2


def test_user_phrases_beat_the_built_in_words(tmp_path):
    fake.build(tmp_path / "x", fmt="json", count=10)
    result = import_google(
        None, [tmp_path / "x"], POLICY, dry_run=True, labels={"Used": "ignore"}
    )
    assert result.stored["app_use"] == 0
    assert result.skipped[("ignored label", "Google Play Store")] > 0


def test_phrases_in_other_scripts_and_accents(tmp_path):
    fake.build(tmp_path / "x", fmt="json", language="french", count=10)
    result = import_google(
        None, [tmp_path / "x"], POLICY, dry_run=True, labels={"A UTILISÉ": "ignore"}
    )
    assert result.stored["app_use"] == 0


# --- the inspector ---------------------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["json", "html"])
def test_inspect_reports_verb_counts_without_wording(tmp_path, fmt):
    fake.build(tmp_path / "x", fmt=fmt, language="invented", count=25)
    text = inspect_takeout([tmp_path / "x"], local_offset="+01:00")

    assert "VERBS" in text and "unrecognised" in text
    for word in ("Zorbed", "Glimmed", "Whispered", "Plinked", "ZZ"):
        assert word not in text


@pytest.mark.parametrize("fmt", ["json", "html"])
def test_show_verbs_prints_frequent_phrases_only(tmp_path, fmt):
    fake.build(tmp_path / "many", fmt=fmt, language="invented", count=25)
    fake.build(tmp_path / "few", fmt=fmt, language="invented", count=5)
    many = inspect_takeout([tmp_path / "many"], local_offset="+01:00", show_verbs=True)
    few = inspect_takeout([tmp_path / "few"], local_offset="+01:00", show_verbs=True)

    assert many.startswith("NOT FOR PASTING") and "VERB PHRASES" in many
    assert "Zorbed" in many and "Whispered to" in many
    assert "Zorbed" not in few and "  none" in few


def test_show_verbs_does_not_print_recognised_verbs_or_other_text(tmp_path):
    fake.build(tmp_path / "x", fmt="json", count=25)
    text = inspect_takeout([tmp_path / "x"], local_offset="+01:00", show_verbs=True)

    assert "VERB PHRASES" in text
    assert "ZZquery" not in text and "ZZpage" not in text and "WhatsApp" not in text


def test_the_labels_file_changes_the_inspect_counts(tmp_path):
    fake.build(tmp_path / "x", fmt="json", language="invented", count=25)
    before = inspect_takeout([tmp_path / "x"], local_offset="+01:00")
    after = inspect_takeout([tmp_path / "x"], local_offset="+01:00", labels=INVENTED)

    assert "Searched for" not in before and "Searched for" in after


def test_the_guard_still_refuses_a_leak_with_show_verbs(tmp_path):
    fake.build(tmp_path / "x", fmt="json", count=3)
    with pytest.raises(TakeoutError):
        inspect_takeout([tmp_path / "x"], show_keys=False, local_offset="bad")


# --- the real CLI ------------------------------------------------------------------------------


def test_cli_labels_file_inspect_and_import(tmp_path, data_dir, ayin):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    fake.build(tmp_path / "x", fmt="json", language="invented", count=25)

    code, out, err = ayin("google", "import", tmp_path / "x", "--account", "google-main")
    assert code != 0 and "google_labels.toml" in err and "ZZ" not in err

    shown = ok(ayin("takeout", "inspect", tmp_path / "x", "--show-verbs"))
    assert "Zorbed" in shown and shown.startswith("NOT FOR PASTING")

    lines = ['[labels]'] + [f'"{p}" = "{w}"' for p, w in INVENTED.items()]
    (data_dir / "google_labels.toml").write_text("\n".join(lines) + "\n")
    first = ok(ayin("google", "import", tmp_path / "x", "--account", "google-main"))
    assert "new events (stored):" in first and "search" in first
    assert "by product (kept / left out):" in first
    assert "Zorbed" not in first and "ZZ" not in first

    (data_dir / "google_labels.toml").write_text('[labels]\n"ZZ" = "nonsense"\n')
    code, out, err = ayin("google", "import", tmp_path / "x", "--account", "google-main")
    assert code != 0 and "nonsense" not in err
    code, out, err = ayin("takeout", "inspect", tmp_path / "x")
    assert code != 0 and "nonsense" not in err


def test_cli_accept_unknown_verbs(tmp_path, data_dir, ayin):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    fake.build(tmp_path / "x", fmt="html", language="invented", count=12)

    code, out, err = ayin("google", "import", tmp_path / "x", "--account", "google-main")
    assert code != 0
    forced = ok(
        ayin(
            "google", "import", tmp_path / "x", "--account", "google-main",
            "--accept-unknown-verbs",
        )
    )
    assert "unrecognised action wording (accepted)" in forced

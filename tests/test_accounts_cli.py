"""`ayin accounts` and the per-account counts in the stats commands."""

import sqlite3

import pytest
from cli_helpers import JANUARY, PROFILE, SAMPLES, ok

from ayin import config
from ayin.generators import fake_tiktok_pair as pair

WINLOG = SAMPLES / "winlog" / "fake_winlog_part1.jsonl"


@pytest.fixture
def configured(data_dir):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    return data_dir


@pytest.fixture
def exports(tmp_path):
    return pair.generate(tmp_path / "exports")


def test_no_accounts_yet(configured, ayin):
    assert "No accounts yet" in ok(ayin("accounts"))


def test_the_table_has_labels_counts_and_whether_an_identity_is_stored(configured, ayin, exports):
    first, second, truth = exports
    ok(ayin("social", "import", first, "--account", "tt-a"))
    ok(ayin("social", "import", second, "--account", "tt-b"))
    ok(ayin("import", *JANUARY, *PROFILE))
    conn = sqlite3.connect(configured / config.DATABASE_FILE)
    conn.execute("UPDATE accounts SET identity_hash = NULL WHERE label = 'tt-b'")
    conn.commit()

    out = ok(ayin("accounts"))

    rows = {line.split()[0]: line.split() for line in out.splitlines()[1:]}
    assert out.splitlines()[0].split() == [
        "LABEL",
        "PLATFORM",
        "EVENTS",
        "FIRST",
        "DAY",
        "LAST",
        "DAY",
        "IDENTITY",
        "OWN-DMS",
    ]
    assert rows["tt-a"][1] == "tiktok" and rows["tt-a"][-2] == "yes"
    assert rows["tt-b"][-2] == "no"
    assert rows["bank-main"][1] == "bank" and rows["bank-main"][-2] == "no"
    assert rows["tt-a"][-1] == "-"  # tt-b has no identity stored yet: no own-account DMs seen
    assert rows["tt-b"][-1] == str(truth.between)
    assert "ZZUSER" not in out and "alpha" not in out


def test_social_stats_show_accounts_only_when_there_are_several(configured, ayin, exports):
    first, second, _ = exports
    ok(ayin("social", "import", first, "--account", "tt-a"))
    assert "BY ACCOUNT" not in ok(ayin("social", "stats"))

    ok(ayin("social", "import", second, "--account", "tt-b"))
    out = ok(ayin("social", "stats"))

    assert "BY ACCOUNT" in out
    block = out.split("BY ACCOUNT")[1]
    assert "tt-a" in block and "tt-b" in block
    assert "ZZUSER" not in out


def test_winlog_stats_show_accounts_when_there_are_several(configured, ayin):
    ok(ayin("winlog", "import", WINLOG))
    assert "BY ACCOUNT" not in ok(ayin("winlog", "stats"))

    ok(ayin("winlog", "import", WINLOG, "--account", "laptop"))
    out = ok(ayin("winlog", "stats"))

    assert "BY ACCOUNT" in out and "laptop" in out and "windows-main" in out


def test_the_data_dir_is_required(ayin, monkeypatch):
    monkeypatch.delenv(config.DATA_DIR_ENV, raising=False)

    code, _, err = ayin("accounts")

    assert code == 2 and config.DATA_DIR_ENV in err

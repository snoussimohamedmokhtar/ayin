"""Accounts in the importers, end to end through the real CLI, on fake data only."""

import json
import sqlite3

import pytest
from cli_helpers import JANUARY, PROFILE, SAMPLES, ok

from ayin import config
from ayin.accounts import AccountError, validate_label
from ayin.analysis.social.data import load_social_events
from ayin.generators import fake_tiktok_pair as pair


@pytest.fixture
def configured(data_dir):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    return data_dir


@pytest.fixture
def exports(tmp_path):
    first, second, truth = pair.generate(tmp_path / "exports")
    return first, second, truth


def database(data_dir) -> sqlite3.Connection:
    conn = sqlite3.connect(data_dir / config.DATABASE_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def per_account(conn, extra="") -> dict[str, int]:
    return dict(
        conn.execute(
            "SELECT a.label, COUNT(*) FROM events e JOIN accounts a ON a.id = e.account_id"
            f" WHERE 1 = 1 {extra} GROUP BY a.label"
        ).fetchall()
    )


def import_both(ayin, exports):
    first, second, _ = exports
    ok(ayin("social", "import", first, "--account", "tt-a"))
    ok(ayin("social", "import", second, "--account", "tt-b"))


def test_two_accounts_keep_their_own_events_even_on_the_same_days(configured, ayin, exports):
    _, _, truth = exports
    import_both(ayin, exports)
    conn = database(configured)

    views = per_account(conn, "AND e.type = 'view'")
    assert views == {"tt-a": truth.views[pair.NAME_A], "tt-b": truth.views[pair.NAME_B]}
    assert truth.shared_days > 10  # the accounts really overlap in time
    accounts = {r["label"]: r for r in conn.execute("SELECT * FROM accounts")}
    assert set(accounts) == {"tt-a", "tt-b"}
    assert all(
        r["platform"] == "tiktok" and len(r["identity_hash"]) == 32 for r in accounts.values()
    )
    assert accounts["tt-a"]["identity_hash"] != accounts["tt-b"]["identity_hash"]


def test_reimporting_adds_nothing(configured, ayin, exports):
    import_both(ayin, exports)
    before = per_account(database(configured))

    out = ok(ayin("social", "import", exports[0], "--account", "tt-a"))

    assert per_account(database(configured)) == before
    assert "0 imported" in out and "0 updated" in out


def test_the_account_is_optional_only_while_the_platform_has_one(configured, ayin, exports):
    first, second, _ = exports
    out = ok(ayin("social", "import", first))
    assert "account: tiktok-main" in out
    out = ok(ayin("social", "import", first))  # the only account is used again
    assert "account: tiktok-main" in out

    ok(ayin("social", "import", second, "--account", "tt-b"))
    code, _, err = ayin("social", "import", first)

    assert code == 1
    assert "2 accounts (tiktok-main, tt-b)" in err
    assert "--account" in err


def test_an_export_under_the_wrong_label_is_refused_without_values(configured, ayin, exports):
    first, second, _ = exports
    import_both(ayin, exports)
    before = per_account(database(configured))

    results = [
        ayin("social", "import", first, "--account", "tt-b"),  # b's label, a's export
        ayin("social", "import", second, "--account", "tt-a"),
    ]

    for code, out, err in results:
        assert code == 1
        assert "does not belong" in err or "another label" in err
        text = out + err
        assert "ZZUSER" not in text and "alpha" not in text and "beta" not in text
    assert per_account(database(configured)) == before


def test_a_new_account_label_with_a_known_identity_is_refused(configured, ayin, exports):
    first, _, _ = exports
    ok(ayin("social", "import", first, "--account", "tt-a"))

    code, _, err = ayin("social", "import", first, "--account", "tt-c")

    assert code == 1 and "another label" in err
    assert "tt-c" not in {r[0] for r in database(configured).execute("SELECT label FROM accounts")}


def test_a_bad_label_is_refused(configured, ayin, exports):
    for label in ("Main Account", "", "x" * 33, "-x", "a_b"):
        code, _, err = ayin("social", "import", exports[0], "--account", label)
        assert code != 0, label
    assert database(configured).execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0
    assert validate_label("google-main") == "google-main"
    with pytest.raises(AccountError):
        validate_label("UPPER")


# --- the guard for an account that has events but no identity yet ------------------------------


def forget_identity(data_dir):
    conn = database(data_dir)
    conn.execute("UPDATE accounts SET identity_hash = NULL")
    conn.commit()


def test_an_empty_identity_is_filled_by_the_same_accounts_export(configured, ayin, exports):
    first, _, _ = exports
    ok(ayin("social", "import", first, "--account", "tt-a"))
    forget_identity(configured)

    out = ok(ayin("social", "import", first, "--account", "tt-a"))

    assert "identity was stored" in out
    stored = database(configured).execute("SELECT identity_hash FROM accounts").fetchone()[0]
    assert stored and len(stored) == 32


def test_another_accounts_export_does_not_fill_an_empty_identity(configured, ayin, exports):
    first, second, _ = exports
    ok(ayin("social", "import", first, "--account", "tt-a"))
    forget_identity(configured)
    before = per_account(database(configured))

    code, out, err = ayin("social", "import", second, "--account", "tt-a")

    assert code == 1
    assert "no account identity yet" in err and "--accept-new-identity" in err
    assert "none of the" in err
    assert "ZZUSER" not in out + err
    assert per_account(database(configured)) == before
    assert database(configured).execute("SELECT identity_hash FROM accounts").fetchone()[0] is None


def test_accepting_a_new_identity_is_possible_on_request(configured, ayin, exports):
    first, second, _ = exports
    ok(ayin("social", "import", first, "--account", "tt-a"))
    forget_identity(configured)

    out = ok(ayin("social", "import", second, "--account", "tt-a", "--accept-new-identity"))

    assert "identity was stored" in out


def test_an_empty_account_takes_its_first_identity_without_overlap(configured, ayin, exports):
    # `tiktok-main` made by a migration but with no events of its own yet is the empty case
    conn = database(configured)
    ok(ayin("social", "import", exports[0], "--account", "tt-a"))  # creates the tables
    conn.execute("INSERT INTO accounts (platform, label) VALUES ('tiktok', 'tt-new')")
    conn.commit()

    ok(ayin("social", "import", exports[1], "--account", "tt-new"))

    assert conn.execute(
        "SELECT identity_hash IS NOT NULL FROM accounts WHERE label = 'tt-new'"
    ).fetchone()[0]


def test_an_export_without_identity_is_refused_for_a_label_that_has_one(configured, ayin, tmp_path):
    first, _, _ = pair.generate(tmp_path / "x")[:3]
    ok(ayin("social", "import", first, "--account", "tt-a"))
    doc = json.loads(first.read_text(encoding="utf-8"))
    del doc["Data Export"]["Profile Info"]
    bare = tmp_path / "bare.json"
    bare.write_text(json.dumps(doc), encoding="utf-8")

    code, _, err = ayin("social", "import", bare, "--account", "tt-a")

    assert code == 1
    assert "no account identity to compare" in err or "profile user name" in err


# --- direct messages between the person's own accounts ----------------------------------------


def test_messages_between_own_accounts_are_recognised(configured, ayin, exports):
    _, _, truth = exports
    first, second, _ = exports
    ok(ayin("social", "import", first, "--account", "tt-a"))
    out = ok(ayin("social", "import", second, "--account", "tt-b"))

    assert f"{truth.between} direct messages are with your own accounts" in out
    events = load_social_events(database(configured))
    own = [e for e in events if e.own_dm]
    assert len(own) == 2 * truth.between
    assert {e.account for e in own} == {"tt-a", "tt-b"}
    outside = [e for e in events if e.stream == "dm" and not e.own_dm]
    assert len(outside) == sum(truth.outside.values())


def test_a_partner_is_stored_as_a_keyed_hash_only(configured, ayin, exports):
    import_both(ayin, exports)
    dump = "\n".join(database(configured).iterdump())

    assert "ZZUSER" not in dump
    metas = [
        json.loads(r[0])
        for r in database(configured).execute("SELECT metadata FROM events WHERE type LIKE 'dm_%'")
    ]
    assert all(len(m["partner"]) == 32 for m in metas)


def test_the_partner_of_old_rows_is_added_on_reimport(configured, ayin, exports):
    import_both(ayin, exports)
    conn = database(configured)
    conn.execute(
        "UPDATE events SET metadata = json_remove(metadata, '$.partner') WHERE type LIKE 'dm_%'"
    )
    conn.commit()
    before = per_account(conn)

    out = ok(ayin("social", "import", exports[0], "--account", "tt-a"))

    assert per_account(conn) == before
    assert "dm: 55 found, 0 imported, 55 updated" in out
    assert len([e for e in load_social_events(conn) if e.account == "tt-a" and e.own_dm]) == 30


def test_a_group_chat_has_no_single_partner(tmp_path, configured, ayin):
    first, _, _ = pair.generate(tmp_path / "g")
    doc = json.loads(first.read_text(encoding="utf-8"))
    chats = doc["Data Export"]["Direct Messages"]["Direct Messages"]["ChatHistory"]
    key = next(k for k in chats if "outsiderone" in k)
    chats[key][0]["From"] = "ZZUSERsomeoneelse"
    chats[key][1]["From"] = "ZZUSERanother"
    path = tmp_path / "group.json"
    path.write_text(json.dumps(doc), encoding="utf-8")

    ok(ayin("social", "import", path, "--account", "tt-a"))

    metas = [
        json.loads(r[0])
        for r in database(configured).execute("SELECT metadata FROM events WHERE type LIKE 'dm_%'")
    ]
    without = [m for m in metas if "partner" not in m]
    assert len(without) == pair.build_pair()[2].outside[pair.NAME_A]


# --- the other importers ----------------------------------------------------------------------


def test_bank_and_windows_get_main_accounts_and_accept_labels(configured, ayin):
    ok(ayin("import", *JANUARY, *PROFILE))
    ok(ayin("import", *JANUARY, *PROFILE, "--account", "bank-second"))
    winlog = SAMPLES / "winlog" / "fake_winlog_part1.jsonl"
    ok(ayin("winlog", "import", winlog))
    ok(ayin("winlog", "import", winlog, "--account", "laptop"))

    conn = database(configured)
    rows = {r["label"]: r["platform"] for r in conn.execute("SELECT * FROM accounts")}
    assert rows == {
        "bank-main": "bank",
        "bank-second": "bank",
        "windows-main": "windows",
        "laptop": "windows",
    }
    counts = per_account(conn)
    assert counts["bank-main"] == counts["bank-second"] > 0  # the same file, a second account
    assert counts["windows-main"] == counts["laptop"] > 0
    assert all(r["identity_hash"] is None for r in conn.execute("SELECT * FROM accounts"))


def test_bank_without_a_label_is_refused_when_there_are_two(configured, ayin):
    ok(ayin("import", *JANUARY, *PROFILE))
    ok(ayin("import", *JANUARY, *PROFILE, "--account", "bank-second"))

    code, _, err = ayin("import", *JANUARY, *PROFILE)

    assert code == 2 and "2 accounts" in err


def test_a_label_cannot_be_shared_between_platforms(configured, ayin):
    ok(ayin("import", *JANUARY, *PROFILE, "--account", "shared"))

    code, _, err = ayin(
        "winlog", "import", SAMPLES / "winlog" / "fake_winlog_part1.jsonl", "--account", "shared"
    )

    assert code == 2 and "another platform" in err


def test_a_missing_file_does_not_create_an_account(configured, ayin, tmp_path):
    code, _, _ = ayin("import", tmp_path / "nope.csv", *PROFILE, "--account", "bank-x")

    assert code == 1
    assert database(configured).execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0

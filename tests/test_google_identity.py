import pytest
from cli_helpers import ok

from ayin import config
from ayin.db import get_connection, init_schema
from ayin.generators import fake_google as fake
from ayin.google import identity, report, times
from ayin.google.importer import GoogleImportError, import_google

POLICY = times.ZonePolicy(60)


@pytest.fixture
def conn(data_dir):
    connection = get_connection(str(data_dir / config.DATABASE_FILE))
    init_schema(connection)
    yield connection
    connection.close()


def run(conn, path, account="google-main", **options):
    return import_google(conn, [path], POLICY, account=account, **options)


def stored_identity(conn, label="google-main"):
    row = conn.execute("SELECT identity_hash FROM accounts WHERE label = ?", (label,)).fetchone()
    return row[0]


def event_count(conn):
    return conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]


# --- the e-mail form ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Someone@Example.COM ", "someone@example.com"),
        ("a.b.c+tag@gmail.com", "abc@gmail.com"),
        ("A.B@googlemail.com", "ab@gmail.com"),
        ("a.b+x@example.com", "a.b+x@example.com"),  # only gmail ignores dots and tags
        ("+tag@gmail.com", None),
        ("no-at-sign", None),
        ("two@@signs.com", None),
        ("a b@example.com", None),
        ("@example.com", None),
        ("", None),
        (None, None),
        (42, None),
    ],
)
def test_normalise_email(value, expected):
    assert identity.normalise_email(value) == expected


# --- finding it in the export ----------------------------------------------------------------


@pytest.mark.parametrize("layout", ["plain", "wrapped"])
def test_the_first_email_of_the_profile_is_found(tmp_path, layout):
    fake.build(tmp_path, fmt="json", count=3, email="First.One@gmail.com", profile_layout=layout)
    found = identity.find([tmp_path])
    assert found.profile_files == 1 and found.email == "firstone@gmail.com"


@pytest.mark.parametrize("layout", ["empty-emails", "no-emails"])
def test_a_profile_without_an_email(tmp_path, layout):
    fake.build(tmp_path, fmt="json", count=3, email="x@example.com", profile_layout=layout)
    found = identity.find([tmp_path])
    assert found.profile_files == 1 and found.email is None


def test_no_profile_at_all(tmp_path):
    fake.build(tmp_path, fmt="html", count=3)
    assert identity.find([tmp_path]) == identity.Found(0, None)


def test_a_profile_that_is_not_json_is_survived(tmp_path):
    fake.build(tmp_path, fmt="json", count=3)
    import zipfile

    with zipfile.ZipFile(next(tmp_path.glob("*.zip")), "a") as z:
        z.writestr("Takeout/Profile/Profile.json", "{not json")
    assert identity.find([tmp_path]) == identity.Found(1, None)


def test_the_account_folder_is_never_opened_for_the_identity(tmp_path):
    fake.build(tmp_path, fmt="json", count=3, account_folder=True)
    import zipfile

    with zipfile.ZipFile(next(tmp_path.glob("*.zip")), "a") as z:
        z.writestr("Takeout/Google Account/Profile.json", '{"emails":[{"value":"a@b.example"}]}')
    assert identity.find([tmp_path]).email is None


# --- the import --------------------------------------------------------------------------------


def test_the_identity_is_stored_as_a_hash_and_nothing_else(tmp_path, conn):
    fake.build(tmp_path, fmt="json", count=6, email="Secret.Person@gmail.com")
    result = run(conn, tmp_path)
    dump = "\n".join(x for x in conn.iterdump() if x.startswith("INSERT")).casefold()

    assert stored_identity(conn) and len(stored_identity(conn)) >= 32
    words = ("secret", "person", "gmail", "zzgiven", "zzfamily", "zzgender", "1999", "elsewhere")
    for word in words:
        assert word not in dump, word
    text = "\n".join(report.render_result(result, "+01:00"))
    assert "identity was stored" in text
    for word in ("secret", "gmail", "ZZ"):
        assert word not in text


def test_same_person_other_spelling_is_the_same_identity(tmp_path, conn):
    fake.build(tmp_path / "a", fmt="json", seed=1, count=5, email="a.b@gmail.com")
    fake.build(tmp_path / "b", fmt="json", seed=2, count=5, email="AB+shopping@googlemail.com")
    run(conn, tmp_path / "a")
    result = run(conn, tmp_path / "b")

    assert "identity was stored" not in "\n".join(result.notes)
    assert result.stored


def test_a_different_person_under_the_same_label_is_refused(tmp_path, conn):
    fake.build(tmp_path / "a", fmt="json", seed=1, count=5, email="one@example.com")
    fake.build(tmp_path / "b", fmt="json", seed=2, count=5, email="two@example.com")
    run(conn, tmp_path / "a")
    before = event_count(conn)

    with pytest.raises(GoogleImportError) as caught:
        run(conn, tmp_path / "b")
    assert "identity differs" in str(caught.value) and "example" not in str(caught.value)
    assert event_count(conn) == before


def test_the_same_identity_under_two_labels_is_refused(tmp_path, conn):
    fake.build(tmp_path / "a", fmt="json", seed=1, count=5, email="one@example.com")
    fake.build(tmp_path / "b", fmt="json", seed=2, count=5, email="ONE@example.com")
    run(conn, tmp_path / "a")
    before = event_count(conn)

    with pytest.raises(GoogleImportError) as caught:
        run(conn, tmp_path / "b", account="google-other")
    assert "another label" in str(caught.value)
    assert event_count(conn) == before


def test_two_accounts_with_two_identities(tmp_path, conn):
    fake.build(tmp_path / "a", fmt="json", seed=1, count=5, email="one@example.com")
    fake.build(tmp_path / "b", fmt="json", seed=2, count=5, email="two@example.com")
    run(conn, tmp_path / "a")
    run(conn, tmp_path / "b", account="google-other")

    assert stored_identity(conn) != stored_identity(conn, "google-other")


def test_no_profile_is_allowed_with_a_note_and_nothing_stored(tmp_path, conn):
    fake.build(tmp_path, fmt="json", count=5)
    result = run(conn, tmp_path)

    assert "identity not checked (no Profile in this export)" in result.notes
    assert stored_identity(conn) is None


def test_no_profile_into_an_account_that_has_an_identity_is_allowed(tmp_path, conn):
    fake.build(tmp_path / "a", fmt="json", seed=1, count=5, email="one@example.com")
    fake.build(tmp_path / "b", fmt="html", seed=2, count=5)
    run(conn, tmp_path / "a")
    result = run(conn, tmp_path / "b")

    assert "identity not checked (no Profile in this export)" in result.notes
    assert result.stored


def test_the_overlap_guard_still_works_without_a_profile(tmp_path, conn):
    fake.build(tmp_path, fmt="json", count=60)
    run(conn, tmp_path)
    with pytest.raises(GoogleImportError) as caught:
        run(conn, tmp_path, account="google-other")
    assert "another Google account" in str(caught.value)


@pytest.mark.parametrize("layout", ["empty-emails", "no-emails"])
def test_a_profile_without_an_email_is_allowed_with_a_note(tmp_path, conn, layout):
    fake.build(tmp_path, fmt="json", count=5, email="x@example.com", profile_layout=layout)
    result = run(conn, tmp_path)
    assert any("no e-mail found" in note for note in result.notes)
    assert stored_identity(conn) is None


def test_an_empty_identity_is_filled_when_the_export_shares_events(tmp_path, conn):
    items = fake.make_items(4, 8, 60)
    fake.build(tmp_path / "a", fmt="json", items=items)  # no Profile: no identity stored
    fake.build(tmp_path / "b", fmt="html", items=items, email="one@example.com")
    run(conn, tmp_path / "a")
    result = run(conn, tmp_path / "b")

    assert stored_identity(conn) is not None
    assert "identity was stored" in "\n".join(result.notes)


def test_an_empty_identity_is_not_filled_by_an_export_sharing_nothing(tmp_path, conn):
    fake.build(tmp_path / "a", fmt="json", seed=1, count=8)
    fake.build(tmp_path / "b", fmt="json", seed=2, count=8, email="one@example.com")
    run(conn, tmp_path / "a")
    before = event_count(conn)

    with pytest.raises(GoogleImportError) as caught:
        run(conn, tmp_path / "b")
    assert "--accept-new-identity" in str(caught.value)
    assert event_count(conn) == before and stored_identity(conn) is None

    run(conn, tmp_path / "b", accept_new_identity=True)
    assert stored_identity(conn) is not None and event_count(conn) > before


def test_an_account_with_no_events_takes_the_first_identity(tmp_path, conn):
    fake.build(tmp_path, fmt="json", count=5, email="one@example.com")
    run(conn, tmp_path)
    assert stored_identity(conn) is not None


def test_a_refused_import_leaves_no_identity_behind(tmp_path, conn):
    fake.build(tmp_path / "a", fmt="json", seed=1, count=8)
    fake.build(tmp_path / "b", fmt="json", seed=2, count=8, email="one@example.com")
    run(conn, tmp_path / "a")
    with pytest.raises(GoogleImportError):
        run(conn, tmp_path / "b")
    assert stored_identity(conn) is None


def test_dry_run_reports_without_touching_anything(tmp_path):
    fake.build(tmp_path / "a", fmt="json", count=5, email="one@example.com")
    fake.build(tmp_path / "b", fmt="json", count=5)
    with_profile = import_google(None, [tmp_path / "a"], POLICY, dry_run=True)
    without = import_google(None, [tmp_path / "b"], POLICY, dry_run=True)

    assert any("Profile e-mail was found" in n for n in with_profile.notes)
    assert "identity not checked (no Profile in this export)" in without.notes
    text = "\n".join(report.render_result(with_profile, "+01:00"))
    assert "one@" not in text and "example" not in text


# --- the real CLI --------------------------------------------------------------------------------


def test_cli_identity_end_to_end_and_accounts_table(tmp_path, data_dir, ayin):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    fake.build(tmp_path / "a", fmt="json", seed=1, count=8)
    fake.build(tmp_path / "b", fmt="json", seed=2, count=8, email="Me.Myself@gmail.com")
    fake.build(tmp_path / "c", fmt="html", seed=3, count=8, email="other@example.com")

    first = ok(ayin("google", "import", tmp_path / "a", "--account", "google-main"))
    assert "identity not checked (no Profile in this export)" in first
    code, out, err = ayin("google", "import", tmp_path / "b", "--account", "google-main")
    assert code != 0 and "--accept-new-identity" in err and "gmail" not in err
    ok(
        ayin(
            "google", "import", tmp_path / "b", "--account", "google-main",
            "--accept-new-identity",
        )
    )
    ok(ayin("google", "import", tmp_path / "c", "--account", "google-second"))
    code, out, err = ayin("google", "import", tmp_path / "c", "--account", "google-main")
    assert code != 0 and "another label" in err

    table = ok(ayin("accounts"))
    rows = {line.split()[0]: line.split() for line in table.splitlines()[1:]}
    assert rows["google-main"][1] == "google" and rows["google-main"][-2] == "yes"
    assert rows["google-second"][-2] == "yes"
    for word in ("gmail", "Me.Myself", "other@", "ZZ"):
        assert word not in table


def test_a_missing_path_is_a_clean_refusal_and_an_empty_folder_imports_nothing(tmp_path, conn):
    for dry in (True, False):
        with pytest.raises(GoogleImportError):
            import_google(
                None if dry else conn, [tmp_path / "nowhere"], POLICY, dry_run=dry, account="a"
            )
    (tmp_path / "empty").mkdir()
    result = import_google(None, [tmp_path / "empty"], POLICY, dry_run=True)
    assert sum(result.stored.values()) == 0

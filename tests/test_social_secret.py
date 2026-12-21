import pytest
from factories import account_id

from ayin import config
from ayin.social.secret import KEY_BYTES, Hasher, SecretError, open_hasher


def key_path():
    return config.social_secret_path()


def add_social_event(conn):
    conn.execute(
        "INSERT INTO events (ts, tz_offset, ts_utc, ts_precision, source, type, dedup_key,"
        " source_file, account_id) VALUES ('2026-01-01T00:00:00', '+01:00',"
        " '2025-12-31T23:00:00Z', 'second', 'social', 'view', 'k', 'f', ?)",
        (account_id(conn, "tiktok"),),
    )
    conn.commit()


def test_first_use_creates_a_key_and_later_uses_it(data_dir, db_conn):
    first = open_hasher(db_conn)
    db_conn.commit()

    assert key_path().stat().st_size == KEY_BYTES
    second = open_hasher(db_conn)
    assert first.digest("content", "x") == second.digest("content", "x")


def test_missing_key_with_social_events_is_refused_and_not_recreated(data_dir, db_conn):
    open_hasher(db_conn)
    db_conn.commit()
    add_social_event(db_conn)
    key_path().unlink()

    with pytest.raises(SecretError, match="Restore social_secret.key from your backup"):
        open_hasher(db_conn)
    assert not key_path().exists()


def test_missing_key_after_check_value_stored_is_refused_even_without_events(data_dir, db_conn):
    open_hasher(db_conn)
    db_conn.commit()
    key_path().unlink()

    with pytest.raises(SecretError, match="missing"):
        open_hasher(db_conn)
    assert not key_path().exists()


def test_wrong_key_file_is_refused(data_dir, db_conn):
    open_hasher(db_conn)
    db_conn.commit()
    key_path().write_bytes(b"\x01" * KEY_BYTES)

    with pytest.raises(SecretError, match="not the key this database was built with"):
        open_hasher(db_conn)


def test_truncated_key_file_is_refused(data_dir, db_conn):
    key_path().write_bytes(b"short")

    with pytest.raises(SecretError, match="not a valid key file"):
        open_hasher(db_conn)


def test_a_key_without_data_is_adopted(data_dir, db_conn):
    key_path().write_bytes(b"\x07" * KEY_BYTES)

    hasher = open_hasher(db_conn)

    assert hasher.digest("a", "b") == Hasher(b"\x07" * KEY_BYTES).digest("a", "b")


def test_digests_are_keyed_and_separated_by_kind():
    a, b = Hasher(b"a" * KEY_BYTES), Hasher(b"b" * KEY_BYTES)

    assert a.digest("content", "link") == a.digest("content", "link")
    assert a.digest("content", "link") != b.digest("content", "link")
    assert a.digest("content", "link") != a.digest("user", "link")
    assert len(a.digest("content", "link")) == 32 and "link" not in a.digest("content", "link")


def test_errors_never_contain_the_key(data_dir, db_conn):
    open_hasher(db_conn)
    db_conn.commit()
    secret = key_path().read_bytes()
    key_path().unlink()

    with pytest.raises(SecretError) as exc:
        open_hasher(db_conn)
    assert secret.hex() not in str(exc.value)

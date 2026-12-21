"""The keyed hash behind content ids, user names and conversation ids.

Raw ids (video links, user names, conversation keys) are never stored. They are replaced by
HMAC-SHA256 under a secret that lives in AYIN_DATA_DIR/social_secret.key, so that knowing a
link is not enough to find out whether it is in your history, while the same link still gets
the same hash every time (repeat counts, dedup).

If the secret is lost, new hashes would silently differ from the stored ones. So a new secret
is created only for a database with no social data; otherwise the import refuses and says to
restore the file. A check value in the database also catches a wrong (restored-from-elsewhere)
key file.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3

from ayin import config

KEY_BYTES = 32
CHECK_NAME = "social_key_check"
HASH_HEX = 32  # 128 bits


class SecretError(Exception):
    """The hash key is missing or wrong. Messages never contain key material."""


class Hasher:
    def __init__(self, key: bytes) -> None:
        self._key = key

    def digest(self, kind: str, value: str) -> str:
        """Keyed hash of `value`, separated by `kind` so a link and a user name never collide."""
        message = f"{kind}\0{value}".encode()
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()[:HASH_HEX]

    def check_value(self) -> str:
        return self.digest("check", "ayin-social-key-check")


def _restore_message(what: str) -> str:
    return (
        f"{what} Hashes made with a new key would not match the ones already stored, so Ayin "
        f"will not create one. Restore {config.SOCIAL_SECRET_FILE} from your backup into your "
        f"data folder ({config.DATA_DIR_ENV}) and run the import again."
    )


def open_hasher(conn: sqlite3.Connection) -> Hasher:
    """The hasher for this database, creating the key only on a database with no social data."""
    path = config.social_secret_path()
    if path is None:
        raise SecretError(f"{config.DATA_DIR_ENV} is not set.")
    stored = conn.execute("SELECT value FROM app_meta WHERE name = ?", (CHECK_NAME,)).fetchone()
    has_data = (
        stored is not None
        or conn.execute(
            "SELECT 1 FROM events WHERE source IN ('social', 'google') LIMIT 1"
        ).fetchone()
    )
    if not path.exists():
        if has_data:
            raise SecretError(
                _restore_message(f"{config.SOCIAL_SECRET_FILE} is missing but social data exists.")
            )
        key = os.urandom(KEY_BYTES)
        try:
            with open(path, "xb") as handle:  # never overwrite an existing file
                handle.write(key)
        except OSError as exc:
            raise SecretError(f"cannot create the key file: {exc.strerror or 'error'}") from None
    else:
        try:
            key = path.read_bytes()
        except OSError as exc:
            raise SecretError(f"cannot read the key file: {exc.strerror or 'error'}") from None
        if len(key) != KEY_BYTES:
            raise SecretError(
                _restore_message(f"{config.SOCIAL_SECRET_FILE} is not a valid key file.")
            )
    hasher = Hasher(key)
    if stored is None:
        conn.execute(
            "INSERT OR REPLACE INTO app_meta (name, value) VALUES (?, ?)",
            (CHECK_NAME, hasher.check_value()),
        )
    elif not hmac.compare_digest(stored["value"], hasher.check_value()):
        raise SecretError(
            _restore_message(
                f"{config.SOCIAL_SECRET_FILE} is not the key this database was built with."
            )
        )
    return hasher

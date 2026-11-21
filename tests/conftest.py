import sqlite3

import pytest

from ayin.config import DATA_DIR_ENV
from ayin.db import get_connection, init_schema


@pytest.fixture(autouse=True)
def _no_real_data_dir(monkeypatch):
    # Tests must never pick up the developer's real AYIN_DATA_DIR (e.g. real rules).
    monkeypatch.delenv(DATA_DIR_ENV, raising=False)


@pytest.fixture
def db_conn(tmp_path) -> sqlite3.Connection:
    conn = get_connection(str(tmp_path / "ayin_test.db"))
    init_schema(conn)
    yield conn
    conn.close()

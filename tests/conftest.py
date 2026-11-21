import sqlite3

import pytest

from ayin.db import get_connection, init_schema


@pytest.fixture
def db_conn(tmp_path) -> sqlite3.Connection:
    conn = get_connection(str(tmp_path / "ayin_test.db"))
    init_schema(conn)
    yield conn
    conn.close()

import json
import sqlite3

import pytest

from ayin.analysis.data import Txn, load_transactions
from ayin.analysis.social.data import load_social_events
from ayin.cli import main
from ayin.config import DATA_DIR_ENV
from ayin.connectors.csv_bank import import_csv
from ayin.connectors.profiles.fake_bank_tn import PROFILE
from ayin.connectors.winlog_json import import_winlog
from ayin.db import get_connection, init_schema
from ayin.generators.fake_bank_year import generate_year
from ayin.generators.fake_tiktok import build_export as build_social_export
from ayin.generators.fake_tiktok import generate as generate_tiktok
from ayin.generators.fake_winlog import generate as generate_winlog
from ayin.merchants.linker import link_entities
from ayin.social.connector import import_social
from ayin.social.mapping import load_mapping


@pytest.fixture(autouse=True, scope="session")
def _no_real_data_dir():
    # Tests must never pick up the developer's real AYIN_DATA_DIR (e.g. real
    # rules). Session-scoped so it also covers session-scoped fixtures.
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv(DATA_DIR_ENV, raising=False)
        yield


@pytest.fixture
def db_conn(tmp_path) -> sqlite3.Connection:
    conn = get_connection(str(tmp_path / "ayin_test.db"))
    init_schema(conn)
    yield conn
    conn.close()


@pytest.fixture(scope="session")
def year_db(tmp_path_factory) -> sqlite3.Connection:
    """The 12-month fake dataset, imported and linked. Read-only: don't mutate."""
    out = tmp_path_factory.mktemp("bank_year")
    conn = get_connection(str(out / "year.db"))
    init_schema(conn)
    for path in generate_year(out):
        import_csv(conn, path, PROFILE)
    link_entities(conn)
    yield conn
    conn.close()


@pytest.fixture(scope="session")
def year_txns(year_db) -> list[Txn]:
    return load_transactions(year_db)


@pytest.fixture(scope="session")
def winlog_db(tmp_path_factory) -> sqlite3.Connection:
    """The ~3 months of fake Windows logs, imported. Read-only: don't mutate."""
    out = tmp_path_factory.mktemp("winlog")
    conn = get_connection(str(out / "winlog.db"))
    init_schema(conn)
    for path in generate_winlog(out):
        import_winlog(conn, path)
    yield conn
    conn.close()


@pytest.fixture(scope="session")
def social_db(tmp_path_factory) -> sqlite3.Connection:
    """The fake TikTok export (12 weeks of views, 2 years of followers), imported. Read-only."""
    out = tmp_path_factory.mktemp("social")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(DATA_DIR_ENV, str(out))  # the keyed-hash secret lives here
        conn = get_connection(str(out / "social.db"))
        init_schema(conn)
        export, _zip = generate_tiktok(out / "export")
        import_social(conn, export, load_mapping("tiktok"), "+01:00")
        yield conn
        conn.close()


def _import_fake_social(out, **options):
    conn = get_connection(str(out / "social.db"))
    init_schema(conn)
    doc, _truth = build_social_export(**options)
    path = out / "export.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    import_social(conn, path, load_mapping("tiktok"), "+01:00")
    return conn


@pytest.fixture(scope="session")
def plain_social_db(tmp_path_factory) -> sqlite3.Connection:
    """The same fake export with none of the activity patterns planted. Read-only."""
    out = tmp_path_factory.mktemp("social_plain")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(DATA_DIR_ENV, str(out))
        conn = _import_fake_social(out, plain=True)
        yield conn
        conn.close()


@pytest.fixture(scope="session")
def drift_only_social_events(tmp_path_factory):
    """The fake export without the late-night rise, so the quiet-gap drift stays a drift."""
    out = tmp_path_factory.mktemp("social_drift")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(DATA_DIR_ENV, str(out))
        conn = _import_fake_social(out, late_rise=False)
        try:
            yield load_social_events(conn)
        finally:
            conn.close()


@pytest.fixture(scope="session")
def social_events(social_db):
    return load_social_events(social_db)


@pytest.fixture(scope="session")
def plain_social_events(plain_social_db):
    return load_social_events(plain_social_db)


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """An empty AYIN_DATA_DIR in a temp folder, outside the repo."""
    path = tmp_path / "data"
    path.mkdir()
    monkeypatch.setenv(DATA_DIR_ENV, str(path))
    return path


@pytest.fixture
def ayin(capsys):
    """Run the real CLI entry point: ayin("report", "--month", ...) -> (code, stdout, stderr)."""

    def run(*args) -> tuple[int, str, str]:
        code = main([str(a) for a in args])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run

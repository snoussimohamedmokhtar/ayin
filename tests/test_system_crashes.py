from dataclasses import replace
from datetime import date

import pytest
from factories import sysev

from ayin.analysis.findings import fingerprint
from ayin.analysis.system.crashes import recurring_crashes
from ayin.analysis.system.data import load_system_events
from ayin.config import DATA_DIR_ENV
from ayin.connectors.winlog_json import import_winlog
from ayin.connectors.winlog_link import apply_winlog_mapping
from ayin.generators import fake_winlog as fake

AS_OF = date(2026, 11, 29)


def _crash(day, app="tool.exe", kind="app_crash", hour="10:00"):
    return sysev(f"{day} {hour}", kind, app=app)


def _with_coverage(*events):
    """Add an early event so the data covers enough days."""
    return [sysev("2026-09-01 08:00", "boot"), *events]


@pytest.fixture
def fake_db(db_conn, tmp_path):
    for path in fake.generate(tmp_path):
        import_winlog(db_conn, path)
    return db_conn


# --- analyzer --------------------------------------------------------------------


def test_planted_app_is_the_only_recurring_crash(winlog_db):
    events = load_system_events(winlog_db)

    (finding,) = recurring_crashes(events, as_of=AS_OF)

    assert finding.numbers == {
        "app": fake.CRASH_APP, "crashes": 7, "hangs": 0, "days": 6,
        "first_day": "2026-10-19", "last_day": "2026-10-30", "ongoing": False,
    }
    first = next(e for e in events if e.app == fake.CRASH_APP)
    assert finding.fingerprint == fingerprint(
        "recurring_crash", {"app": fake.CRASH_APP, "first": first.ref}
    )
    assert len(finding.evidence) == 7


def test_three_crashes_on_one_day_are_not_enough():
    events = _with_coverage(*(_crash("2026-11-02", hour=h) for h in ("09:00", "10:00", "11:00")))

    assert recurring_crashes(events, as_of=AS_OF) == []
    assert len(recurring_crashes(events, as_of=AS_OF, min_days=1)) == 1


def test_episodes_split_on_long_gaps_and_each_is_its_own_insight():
    events = _with_coverage(
        _crash("2026-09-10"), _crash("2026-09-12"), _crash("2026-09-15"),
        _crash("2026-11-02"), _crash("2026-11-04"), _crash("2026-11-05", kind="app_hang"),
    )

    first, second = recurring_crashes(events, as_of=date(2026, 11, 10))

    assert (first.numbers["first_day"], second.numbers["first_day"]) == ("2026-09-10", "2026-11-02")
    assert first.fingerprint != second.fingerprint
    assert (second.numbers["crashes"], second.numbers["hangs"]) == (2, 1)
    assert second.numbers["ongoing"] is True and first.numbers["ongoing"] is False
    assert "2 crashes and 1 hangs" in second.summary


def test_apps_are_counted_separately():
    events = _with_coverage(
        _crash("2026-11-02", "a.exe"), _crash("2026-11-03", "b.exe"), _crash("2026-11-04", "a.exe"),
    )

    assert recurring_crashes(events, as_of=AS_OF) == []


def test_thresholds_are_parameters():
    events = _with_coverage(_crash("2026-11-02"), _crash("2026-11-03"))

    assert recurring_crashes(events, as_of=AS_OF) == []
    assert len(recurring_crashes(events, as_of=AS_OF, min_crashes=2)) == 1


def test_short_data_gives_insufficient_data():
    events = [_crash("2026-11-02"), _crash("2026-11-03"), _crash("2026-11-04")]

    (finding,) = recurring_crashes(events, as_of=date(2026, 11, 5))

    assert finding.type == "insufficient_data"
    assert finding.numbers["have"] == {"days_of_data": 4}
    assert finding.numbers["need"] == {"days_of_data": 14}


def test_survives_a_rebuild(winlog_db):
    events = load_system_events(winlog_db)
    rebuilt = [replace(e, event_id=e.event_id + 5_000) for e in reversed(events)]

    assert [f.fingerprint for f in recurring_crashes(rebuilt, as_of=AS_OF)] == [
        f.fingerprint for f in recurring_crashes(events, as_of=AS_OF)
    ]


# --- applying the mapping, application entities ----------------------------------------


def _apps(conn):
    return conn.execute(
        "SELECT en.canonical_name AS app, l.method, COUNT(*) AS n FROM event_entities l"
        " JOIN entities en ON en.id = l.entity_id WHERE l.role = 'application'"
        " GROUP BY 1, 2 ORDER BY 1, 2"
    ).fetchall()


def test_apply_links_crashing_apps_as_entities_and_is_idempotent(fake_db):
    first = apply_winlog_mapping(fake_db)

    assert first.retyped == 0 and first.apps_linked == 9
    assert [(r["app"], r["n"]) for r in _apps(fake_db)] == [
        ("mailclient.exe", 1), ("musicbox.exe", 1), (fake.CRASH_APP, 7),
    ]
    kinds = {r["kind"] for r in fake_db.execute("SELECT kind FROM entities")}
    assert kinds == {"application"}

    again = apply_winlog_mapping(fake_db)
    assert again.apps_linked == 9
    assert fake_db.execute("SELECT COUNT(*) FROM event_entities").fetchone()[0] == 9
    assert fake_db.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 3


def test_a_mapping_change_retypes_imported_events(fake_db, tmp_path, monkeypatch):
    (tmp_path / "winlog_events.toml").write_text(
        '[[event]]\ntype = "boot"\nlog = "System"\nprovider = "EventLog"\nids = [6005]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv(DATA_DIR_ENV, str(tmp_path))
    before = fake_db.execute(
        "SELECT COUNT(*) FROM events WHERE type = 'boot'"
    ).fetchone()[0]

    result = apply_winlog_mapping(fake_db)

    after = fake_db.execute("SELECT COUNT(*) FROM events WHERE type = 'boot'").fetchone()[0]
    assert result.retyped > 0 and after == 2 * before  # every boot also logs EventLog 6005


def test_manual_application_links_are_kept_and_win(fake_db):
    apply_winlog_mapping(fake_db)
    crash = fake_db.execute(
        "SELECT event_id FROM event_entities WHERE role = 'application' ORDER BY event_id LIMIT 1"
    ).fetchone()["event_id"]
    fake_db.execute("INSERT INTO entities (kind, canonical_name) VALUES ('application', 'Merged')")
    merged = fake_db.execute("SELECT id FROM entities WHERE canonical_name = 'Merged'").fetchone()
    fake_db.execute("DELETE FROM event_entities WHERE event_id = ?", (crash,))
    fake_db.execute(
        "INSERT INTO event_entities (event_id, entity_id, role, method) VALUES (?, ?, ?, 'manual')",
        (crash, merged["id"], "application"),
    )
    fake_db.commit()

    result = apply_winlog_mapping(fake_db)

    assert result.manual_kept == 1 and result.apps_linked == 8
    loaded = {e.event_id: e.app for e in load_system_events(fake_db)}
    assert loaded[crash] == "Merged"

import json

import pytest

from ayin import config
from ayin.db import get_connection, init_schema
from ayin.generators import fake_google as fake
from ayin.google import report, times
from ayin.google.importer import import_google

POLICY = times.ZonePolicy(60)


@pytest.fixture
def conn(data_dir):
    connection = get_connection(str(data_dir / config.DATABASE_FILE))
    init_schema(connection)
    yield connection
    connection.close()


def rendered(conn) -> str:
    return "\n".join(report.render_stats(report.collect(conn)))


def test_no_accounts():
    assert report.render_stats([]) == ["No Google accounts yet."]


def test_per_account_and_type_counts(tmp_path, conn):
    a = fake.build(tmp_path / "a", fmt="json", seed=1, count=8, chrome_count=4)
    b = fake.build(tmp_path / "b", fmt="html", seed=2, count=5)
    import_google(conn, [tmp_path / "a"], POLICY, account="google-main")
    import_google(conn, [tmp_path / "b"], POLICY, account="google-second")
    stats = {s.label: s for s in report.collect(conn)}

    assert stats["google-main"].events == sum(a.events.values())
    assert stats["google-second"].events == sum(b.events.values())
    assert {t.type: t.events for t in stats["google-main"].types} == dict(a.events)
    chrome = stats["google-main"].chrome
    assert chrome is not None and chrome[0] == 4


def test_hours_are_shown_except_for_the_day_level_stream(tmp_path, conn):
    fake.build(tmp_path, fmt="json", count=8)
    import_google(conn, [tmp_path], POLICY, account="google-main")
    by_type = {t.type: t for s in report.collect(conn) for t in s.types}

    assert by_type["app_use"].hours is None
    assert sum(by_type["search"].hours) == by_type["search"].events
    text = rendered(conn)
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("  app_use"))
    block = [lines[start]]
    for line in lines[start + 1 :]:
        if not line.startswith("    "):
            break
        block.append(line)
    assert any("day level only" in line for line in block)
    assert not any("HOUR" in line for line in block)


def test_days_and_active_days(tmp_path, conn):
    fake.build(tmp_path, fmt="json", count=20, days=10)
    import_google(conn, [tmp_path], POLICY, account="google-main")
    stat = next(t for s in report.collect(conn) for t in s.types if t.type == "search")

    assert stat.first_day >= "2026-04-01" and stat.last_day <= "2026-04-12"
    assert 1 <= stat.active_days <= 11


def test_the_last_import_is_remembered_as_counts(tmp_path, conn):
    fake.build(tmp_path, fmt="html", count=6)
    import_google(conn, [tmp_path], POLICY, account="google-main")
    first = report.collect(conn)[0].last_import
    import_google(conn, [tmp_path], POLICY, account="google-main")
    second = report.collect(conn)[0].last_import

    assert first["stored"] and not second["stored"]
    assert sum(second["duplicates"].values()) == sum(first["stored"].values()) + sum(
        first["duplicates"].values()
    )
    assert any(key.startswith("ads|") for key in first["skipped"])
    json.dumps(first)  # plain numbers and fixed words only


def test_the_stats_hold_no_value(tmp_path, conn):
    fake.build(tmp_path / "a", fmt="json", count=8, chrome_count=4)
    fake.build(tmp_path / "b", fmt="html", count=8)
    import_google(conn, [tmp_path / "a"], POLICY, account="google-main")
    import_google(conn, [tmp_path / "b"], POLICY, account="google-second", accept_overlap=True)
    text = rendered(conn)

    for word in ("ZZ", "http", "WhatsApp", "query", ".example", "takeout-2026"):
        assert word not in text, word
    assert "LAST IMPORT" in text and "ACCOUNT  google-main" in text

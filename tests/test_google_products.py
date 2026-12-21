import pytest

from ayin import config
from ayin.db import get_connection, init_schema
from ayin.generators import fake_google as fake
from ayin.google import report, rules, times
from ayin.google.importer import import_google

POLICY = times.ZonePolicy(60)


@pytest.fixture
def conn(data_dir):
    connection = get_connection(str(data_dir / config.DATABASE_FILE))
    init_schema(connection)
    yield connection
    connection.close()


def run(conn, path, **options):
    return import_google(conn, [path], POLICY, account="google-main", **options)


@pytest.mark.parametrize(
    ("product", "verb", "event_type", "reason"),
    [
        ("Google Analytics", "Visited", "site_activity", None),
        ("Google Analytics", "Viewed", "site_activity", None),
        ("Google Analytics", "Searched for", None, "other verb"),
        ("Images", "Searched for", "search", None),
        ("Images", "Viewed", None, "other verb"),
        ("Images", "Visited", None, "other verb"),
        ("AI Mode", "Prompted", "ai_prompt", None),
        ("AI Mode", "Searched for", "ai_prompt", None),
        ("AI Mode", "Viewed", None, "other verb"),
        ("Help", "Used", None, "excluded product"),
        ("Help", "Visited", None, "excluded product"),
    ],
)
def test_new_product_rules(product, verb, event_type, reason):
    decision = rules.classify(product, verb)
    assert (decision.event_type, decision.reason) == (event_type, reason)


def test_site_activity_is_kept_out_of_combined_features():
    assert "site_activity" in rules.EXCLUDED_FROM_COMBINED
    assert "site_activity" in rules.EVENT_TYPES


@pytest.mark.parametrize("fmt", ["json", "html"])
@pytest.mark.parametrize("language", ["english", "french", "arabic"])
def test_extra_products_counts(tmp_path, conn, fmt, language):
    truth = fake.build(tmp_path, fmt=fmt, language=language, count=10, extras=True)
    result = run(conn, tmp_path)

    assert dict(result.stored) == dict(truth.events)
    assert truth.events["site_activity"] == 10
    left = {}
    for (reason, _), count in result.skipped.items():
        left[reason] = left.get(reason, 0) + count
    assert left == dict(truth.skipped)
    assert result.kept["Google Analytics"] == 10
    assert result.kept["Images"] == 10  # the searches only
    assert result.skipped[("other verb", "Images")] == 10
    assert result.skipped[("excluded product", "Help")] == 10


def test_site_activity_stores_only_a_hashed_target(tmp_path, conn):
    fake.build(tmp_path, fmt="json", count=6, extras=True)
    run(conn, tmp_path)
    rows = conn.execute("SELECT metadata, text FROM events WHERE type = 'site_activity'").fetchall()
    dump = "\n".join(r[0] for r in rows)

    assert len(rows) == 6 and all(r[1] is None for r in rows)
    for word in ("my-site", "ZZ", "domain", "title", "example"):
        assert word not in dump, word
    assert "target" in dump


def test_ai_mode_stores_nothing_of_the_prompt(tmp_path, conn):
    fake.build(tmp_path, fmt="json", count=6, extras=True)
    run(conn, tmp_path)
    dump = "\n".join(
        r[0] + (r[1] or "") for r in conn.execute("SELECT metadata, text FROM events")
    )

    assert "aimode" not in dump.lower() and "secret" not in dump


def test_dry_run_lists_every_product_with_counts(tmp_path, conn):
    truth = fake.build(tmp_path, fmt="json", count=8, extras=True)
    result = run(conn, tmp_path, dry_run=True)
    text = "\n".join(report.render_result(result, "+01:00"))

    assert "by product (kept / left out):" in text
    for name in ("Google Analytics", "Images", "AI Mode", "Help", "Search", "YouTube"):
        assert f"    {name}: " in text, name
    assert "    Images: 8 / 8" in text and "    Help: 0 / 8" in text
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    assert truth.events["site_activity"] == 8

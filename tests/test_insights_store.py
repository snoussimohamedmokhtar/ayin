from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest

from ayin.analysis.pipeline import analyze
from ayin.insights.store import (
    InsightError,
    find_insight,
    latest_run,
    list_insights,
    save_run,
    set_status,
)

AS_OF = date(2026, 12, 31)
T0 = datetime(2027, 1, 5, 9, 0, 0)


@pytest.fixture(scope="module")
def findings(year_txns):
    return analyze(year_txns, as_of=AS_OF)


def _anomaly(conn):
    (insight,) = list_insights(conn, types=["anomaly"])
    return insight


def test_pipeline_runs_every_analyzer_and_ignores_future_data(year_txns, findings):
    assert {f.type for f in findings} == {
        "monthly_summary",
        "recurring",
        "price_change",
        "missed_recurring",
        "anomaly",
        "cashflow_projection",
    }
    mid_year = date(2026, 6, 30)
    truncated = [t for t in year_txns if t.day <= mid_year]
    assert analyze(year_txns, as_of=mid_year) == analyze(truncated, as_of=mid_year)
    assert analyze([], as_of=AS_OF) == []


def test_first_run_stores_everything_as_new(db_conn, year_txns, findings):
    result = save_run(db_conn, findings, year_txns, as_of=AS_OF, now=T0)

    assert (result.new, result.updated, result.unchanged, result.stale) == (len(findings), 0, 0, 0)
    stored = list_insights(db_conn)
    assert len(stored) == len(findings)
    assert {i.status for i in stored} == {"new"}
    run = latest_run(db_conn)
    assert run["as_of"] == "2026-12-31" and run["finding_count"] == len(findings)


def test_same_data_twice_changes_nothing_but_last_seen(db_conn, year_txns, findings):
    save_run(db_conn, findings, year_txns, as_of=AS_OF, now=T0)
    before = list_insights(db_conn)

    result = save_run(db_conn, findings, year_txns, as_of=AS_OF, now=T0 + timedelta(days=1))

    assert (result.new, result.updated, result.unchanged) == (0, 0, len(findings))
    after = list_insights(db_conn)
    assert [replace(i, last_seen="") for i in after] == [replace(i, last_seen="") for i in before]
    assert {i.last_seen for i in after} == {"2027-01-06T09:00:00"}
    assert {i.updated_at for i in after} == {"2027-01-05T09:00:00"}
    assert db_conn.execute("SELECT COUNT(*) FROM insights").fetchone()[0] == len(findings)


def test_dismissed_stays_dismissed_while_numbers_refresh(db_conn, year_txns, findings):
    save_run(db_conn, findings, year_txns, as_of=AS_OF, now=T0)
    anomaly = _anomaly(db_conn)
    set_status(db_conn, anomaly.fingerprint, "dismissed", "bought a sofa", now=T0)

    changed = [
        replace(f, numbers={**f.numbers, "z_score": 99.0}) if f.type == "anomaly" else f
        for f in findings
    ]
    result = save_run(db_conn, changed, year_txns, as_of=AS_OF, now=T0 + timedelta(days=1))

    assert result.updated == 1
    (refreshed,) = list_insights(db_conn, types=["anomaly"])
    assert refreshed.status == "dismissed"
    assert refreshed.note == "bought a sofa"
    assert refreshed.numbers["z_score"] == 99.0
    assert refreshed.updated_at == "2027-01-06T09:00:00"
    assert refreshed.first_seen == "2027-01-05T09:00:00"


def test_insights_not_produced_any_more_are_stale_and_hidden(db_conn, year_txns, findings):
    save_run(db_conn, findings, year_txns, as_of=AS_OF, now=T0)
    kept = [f for f in findings if f.type != "anomaly"]

    result = save_run(db_conn, kept, year_txns, as_of=AS_OF, now=T0 + timedelta(days=1))

    assert result.stale == 1
    assert list_insights(db_conn, types=["anomaly"]) == []
    (old,) = list_insights(db_conn, types=["anomaly"], include_stale=True)
    assert old.current is False and old.status == "new"


def test_evidence_is_stored_as_source_and_dedup_key(db_conn, year_txns, findings):
    save_run(db_conn, findings, year_txns, as_of=AS_OF, now=T0)
    one_off = next(t for t in year_txns if t.text == "MEUBLES CARTHAGE")

    assert _anomaly(db_conn).evidence == ((one_off.source, one_off.dedup_key),)
    columns = [r["name"] for r in db_conn.execute("PRAGMA table_info(insight_evidence)")]
    assert columns == ["insight_id", "source", "account", "dedup_key"]


def test_rebuilt_database_gives_identical_insights(db_conn, tmp_path, year_txns, findings):
    from ayin.db import get_connection, init_schema

    save_run(db_conn, findings, year_txns, as_of=AS_OF, now=T0)
    rebuilt = [replace(t, event_id=t.event_id + 5_000) for t in reversed(year_txns)]
    other = get_connection(str(tmp_path / "rebuilt.db"))
    init_schema(other)
    save_run(other, analyze(rebuilt, as_of=AS_OF), rebuilt, as_of=AS_OF, now=T0)

    assert list_insights(other) == list_insights(db_conn)
    other.close()


def test_set_status_by_prefix_with_note(db_conn, year_txns, findings):
    save_run(db_conn, findings, year_txns, as_of=AS_OF, now=T0)
    anomaly = _anomaly(db_conn)

    later = T0 + timedelta(1)
    accepted = set_status(db_conn, anomaly.fingerprint[:8], "accepted", "yes", now=later)
    assert (accepted.status, accepted.note) == ("accepted", "yes")
    assert accepted.updated_at == "2027-01-06T09:00:00"

    same = set_status(db_conn, anomaly.short_id, "accepted", now=T0 + timedelta(2))
    assert same.note == "yes"  # no note given: keeps the old one
    assert same.updated_at == "2027-01-06T09:00:00"  # nothing changed


def test_set_status_errors(db_conn, year_txns, findings):
    save_run(db_conn, findings, year_txns, as_of=AS_OF, now=T0)
    anomaly = _anomaly(db_conn)

    with pytest.raises(InsightError, match="at least 6"):
        find_insight(db_conn, anomaly.fingerprint[:3])
    with pytest.raises(InsightError, match="No insight"):
        find_insight(db_conn, "zzzzzzzz")
    with pytest.raises(InsightError, match="Unknown status"):
        set_status(db_conn, anomaly.short_id, "maybe", now=T0)


def test_ambiguous_prefix_is_an_error(db_conn, year_txns, findings):
    twins = [
        replace(f, fingerprint="abcdef" + str(i) + "0" * 57)
        for i, f in enumerate(findings[:2])
    ]
    save_run(db_conn, twins, year_txns, as_of=AS_OF, now=T0)

    with pytest.raises(InsightError, match="matches 2"):
        find_insight(db_conn, "abcdef")
    assert find_insight(db_conn, "abcdef0").fingerprint == twins[0].fingerprint


def test_run_is_all_or_nothing(db_conn, year_txns, findings):
    broken = replace(findings[0], evidence=(10**9,))  # an event that isn't in txns

    with pytest.raises(KeyError):
        save_run(db_conn, [*findings[1:3], broken], year_txns, as_of=AS_OF, now=T0)

    assert db_conn.execute("SELECT COUNT(*) FROM insights").fetchone()[0] == 0
    assert latest_run(db_conn) is None

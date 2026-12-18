from datetime import date, datetime

import pytest

from ayin.analysis.pipeline import analyze, coverage
from ayin.analysis.system.data import load_system_events
from ayin.analysis.system.late_night import late_night
from ayin.generators import fake_winlog as fake
from ayin.insights.store import list_insights, run_sources, save_run, set_status
from ayin.report import render_report

AS_OF = date(2026, 12, 31)  # the bank year ends here; the fake logs end on 2026-11-29
NOW = datetime(2027, 1, 5, 9, 0, 0)
BANK_TYPES = {
    "monthly_summary", "recurring", "price_change", "missed_recurring", "anomaly",
    "cashflow_projection",
}


@pytest.fixture(scope="module")
def system_events(winlog_db):
    return load_system_events(winlog_db)


def _save(conn, txns, events, as_of=AS_OF):
    findings = analyze(txns, as_of=as_of, system_events=events)
    save_run(conn, findings, txns, as_of=as_of, now=NOW, system_events=events)
    return findings


def _flat(text: str) -> str:
    """The report with line wrapping undone, for phrase checks."""
    return " ".join(text.split())


def _system(report: str, month: str) -> str:
    return _flat(report[report.index(f"SYSTEM ACTIVITY IN {month}"):])


# --- pipeline -------------------------------------------------------------------


def test_adding_system_events_never_changes_bank_results(year_txns, system_events):
    bank_only = analyze(year_txns, as_of=AS_OF)
    both = analyze(year_txns, as_of=AS_OF, system_events=system_events)

    assert [f for f in both if f.type in BANK_TYPES] == bank_only


def test_each_source_uses_its_own_last_day(year_txns, system_events):
    findings = analyze(year_txns, as_of=AS_OF, system_events=system_events)

    (trend,) = [f for f in findings if f.type == "late_night"]
    assert trend == late_night(system_events, as_of=fake.END)[0]  # not Dec 31: no fake gap
    assert not [f for f in findings if f.type == "usage_gap" and f.numbers["ongoing"]]
    assert {c.name: c.as_of for c in coverage(year_txns, system_events, as_of=AS_OF)} == {
        "bank_csv": AS_OF, "winlog": fake.END,
    }


def test_system_findings_on_the_fake_data(system_events):
    findings = analyze([], as_of=AS_OF, system_events=system_events)

    types = sorted({f.type for f in findings})
    assert types == [
        "late_night", "recurring_crash", "shutdown_cluster", "system_usage",
        "unexpected_shutdowns", "usage_gap",
    ]
    assert not [f for f in findings if f.type == "rhythm_drift"]


def test_data_after_as_of_is_ignored_for_system_events(system_events):
    mid = date(2026, 10, 14)
    truncated = [e for e in system_events if e.day <= mid]

    assert analyze([], as_of=mid, system_events=system_events) == analyze(
        [], as_of=mid, system_events=truncated
    )


# --- saving runs -----------------------------------------------------------------------


def test_run_sources_are_recorded(db_conn, year_txns, system_events):
    _save(db_conn, year_txns, system_events)

    run_id = db_conn.execute("SELECT MAX(id) FROM analysis_runs").fetchone()[0]
    rows = [dict(r) for r in run_sources(db_conn, run_id)]
    assert [(r["source"], r["data_start"], r["data_end"], r["as_of"]) for r in rows] == [
        ("bank_csv", "2026-01-01", "2026-12-31", "2026-12-31"),
        ("winlog", "2026-09-07", "2026-11-29", "2026-11-29"),
    ]
    assert rows[1]["event_count"] == len(system_events)


def test_system_evidence_is_stored_as_refs(db_conn, system_events):
    _save(db_conn, [], system_events)

    (crash,) = list_insights(db_conn, types=["recurring_crash"])
    expected = sorted(
        (e.source, e.dedup_key) for e in system_events
        if e.type == "app_crash" and e.app == fake.CRASH_APP
    )
    assert list(crash.evidence) == expected


# --- report ----------------------------------------------------------------------------


def test_october_system_activity(db_conn, year_txns, system_events):
    _save(db_conn, year_txns, system_events)

    report = render_report(db_conn, "2026-10")

    assert "Sources: bank_csv 2026-01-01..2026-12-31" in _flat(report)
    assert "winlog 2026-09-07..2026-11-29" in _flat(report)
    system = _system(report, "2026-10")
    assert "Computer on 26 of 31 days" in system
    assert "2 with an estimated end" in system
    assert "Unexpected shutdowns in 2026-10: 2." in system
    assert "2 unexpected shutdowns within 3 days: 2026-10-13, 2026-10-15." in system
    assert f"{fake.CRASH_APP}: 7 crashes on 6 days" in system
    assert "The computer was not used for 7 days, from 2026-09-28 to 2026-10-04." in system
    assert "Late nights (23:00-05:00) in 2026-10:" in system
    assert "not that someone was using it" in system
    assert report.index("PROJECTION") < report.index("SYSTEM ACTIVITY")


def test_november_shows_the_late_night_rise(db_conn, year_txns, system_events):
    _save(db_conn, year_txns, system_events)

    system = _system(render_report(db_conn, "2026-11"), "2026-11")

    assert "Late nights (computer on during 23:00-05:00) are up" in system
    assert "photoeditor" not in system  # the episode was in October
    assert "system insights from other months are still new" in system


def test_month_without_system_data(db_conn, year_txns, system_events):
    _save(db_conn, year_txns, system_events)

    system = _system(render_report(db_conn, "2026-12"), "2026-12")

    assert "no Windows events in this month" in system


def test_bank_only_report_has_no_system_section_or_sources_line(db_conn, year_txns):
    _save(db_conn, year_txns, [])

    report = render_report(db_conn)

    assert "SYSTEM ACTIVITY" not in report and "Sources:" not in report


def test_system_only_report_has_no_bank_sections(db_conn, system_events):
    _save(db_conn, [], system_events)

    report = render_report(db_conn, "2026-10")

    assert "SYSTEM ACTIVITY IN 2026-10" in report
    for bank in ("SUMMARY", "RECURRING ITEMS", "PROJECTION", "ANOMALIES"):
        assert bank not in report


def test_insufficient_data_is_shown_as_counts(db_conn, system_events):
    _save(db_conn, [], system_events, as_of=date(2026, 9, 27))

    report = render_report(db_conn, "2026-09")

    assert "Data 2026-09-07..2026-09-27, analysed as of 2026-09-27" in report
    assert (
        "Not enough data for the late-night trend yet: 3 complete weeks with use "
        "(need 7 complete weeks with use)" in _flat(report)
    )
    assert "are up" not in report


def test_dismissed_system_insight_is_left_out_and_report_is_deterministic(
    db_conn, year_txns, system_events
):
    _save(db_conn, year_txns, system_events)
    (cluster,) = list_insights(db_conn, types=["shutdown_cluster"])
    set_status(db_conn, cluster.short_id, "dismissed", now=NOW)

    first = render_report(db_conn, "2026-10")

    assert "within 3 days" not in first
    assert first == render_report(db_conn, "2026-10")

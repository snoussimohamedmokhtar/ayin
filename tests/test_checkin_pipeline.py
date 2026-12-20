from datetime import date, datetime, timedelta

from test_checkin_correlate import M, build_events, checkins, level, noise

from ayin.analysis.pipeline import analyze, coverage
from ayin.insights.store import list_insights, run_sources, save_run

AS_OF = M + timedelta(days=80)
NOW = datetime(2027, 1, 5, 9, 0, 0)


def data():
    events, counts = build_events(10)
    return events, checkins(10, lambda d: level(counts[d]), noise(5))


def test_findings_are_added_only_when_check_ins_exist():
    events, items = data()
    without = analyze([], as_of=AS_OF, social_events=events)
    with_ = analyze([], as_of=AS_OF, social_events=events, checkins=items)

    assert with_[: len(without)] == without
    assert {f.type for f in with_[len(without) :]} == {"checkin_association", "checkin_summary"}
    assert analyze([], as_of=AS_OF, social_events=events, checkins=[]) == without


def test_check_ins_are_their_own_coverage_source():
    events, items = data()
    names = {c.name: c for c in coverage([], [], events, items, as_of=AS_OF)}

    assert names["checkin"].count == 70
    assert names["checkin"].data_start == M and names["checkin"].as_of == M + timedelta(days=69)


def test_evidence_is_stored_as_checkin_dates_and_the_run_lists_the_source(db_conn):
    events, items = data()
    findings = analyze([], as_of=AS_OF, social_events=events, checkins=items)
    save_run(db_conn, findings, [], as_of=AS_OF, now=NOW, social_events=events, checkins=items)

    insights = {i.type: i for i in list_insights(db_conn)}
    refs = insights["checkin_association"].evidence
    assert refs and all(source == "checkin" for source, _key in refs)
    assert all(date.fromisoformat(key) for _source, key in refs)
    (run_id,) = {row[0] for row in db_conn.execute("SELECT id FROM analysis_runs")}
    assert "checkin" in [row["source"] for row in run_sources(db_conn, run_id)]


def test_insufficient_data_finding_is_stored_and_replaced_by_results(db_conn):
    events, items = data()
    short = [c for c in items if c.day < M + timedelta(days=35)]
    first = analyze([], as_of=AS_OF, social_events=events, checkins=short)
    save_run(db_conn, first, [], as_of=AS_OF, now=NOW, social_events=events, checkins=short)

    def pending():
        return [
            i
            for i in list_insights(db_conn)
            if i.type == "insufficient_data" and i.numbers["analysis"] == "checkin_associations"
        ]

    assert pending()
    again = analyze([], as_of=AS_OF, social_events=events, checkins=items)
    save_run(db_conn, again, [], as_of=AS_OF, now=NOW, social_events=events, checkins=items)

    assert not pending()

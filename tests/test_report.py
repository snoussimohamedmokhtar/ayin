from datetime import date, datetime

import pytest

from ayin.analysis.pipeline import analyze
from ayin.insights.store import list_insights, save_run, set_status
from ayin.report import ReportError, render_report

AS_OF = date(2026, 12, 31)
NOW = datetime(2027, 1, 5, 9, 0, 0)


@pytest.fixture
def stored(db_conn, year_txns):
    save_run(db_conn, analyze(year_txns, as_of=AS_OF), year_txns, as_of=AS_OF, now=NOW)
    return db_conn


def _section(report: str, title: str) -> str:
    """Text of the section whose heading starts with `title` (up to the next blank line)."""
    start = report.index(title)
    return report[start : report.index("\n\n", start)]


def test_default_month_is_the_as_of_month_and_has_every_section(stored):
    report = render_report(stored)

    assert report.startswith("AYIN MONTHLY REPORT  2026-12\n")
    assert "Data 2026-01-01..2026-12-31, analysed as of 2026-12-31" in report
    for heading in (
        "SUMMARY 2026-12",
        "RECURRING ITEMS",
        "PRICE CHANGES IN 2026-12",
        "MISSED PAYMENTS IN 2026-12",
        "ANOMALIES IN 2026-12",
        "PROJECTION 2027-01..2027-03 (TND)",
        "Assumptions:",
    ):
        assert heading in report
    assert report.endswith("\n") and not report.endswith("\n\n")


def test_summary_section_has_income_spending_net_and_categories(stored, year_txns):
    summary = _section(render_report(stored, "2026-12"), "SUMMARY")

    assert "Income    3,200.000 TND" in summary
    assert "Spending  -" in summary
    assert "Net       +" in summary
    assert "By category: housing -900.000 TND" in summary  # largest first


def test_recurring_items_lists_the_five_series(stored):
    recurring = _section(render_report(stored), "RECURRING ITEMS")

    for line in (
        "Employer  monthly  +3,200.000 TND",
        "Landlord  monthly  -900.000 TND",
        "Savings Account  monthly  -300.000 TND",
        "StreamFlix  monthly  -34.900 TND",
        "Hammam El Bey  weekly  ~",
    ):
        assert line in recurring


def test_planted_patterns_show_up_in_their_own_months(stored):
    assert "StreamFlix changed from -29.900 TND to -34.900 TND (+16.7%)" in _section(
        render_report(stored, "2026-08"), "PRICE CHANGES"
    )
    assert "Employer" in _section(render_report(stored, "2026-06"), "MISSED PAYMENTS")
    assert "MEUBLES CARTHAGE" in _section(render_report(stored, "2026-09"), "ANOMALIES")
    assert "MEUBLES CARTHAGE" not in _section(render_report(stored, "2026-12"), "ANOMALIES")


def test_pointer_to_new_insights_from_other_months(stored):
    report = render_report(stored, "2026-12")

    assert (
        "3 insights from other months are still new: see `ayin insights list --status new`"
        in report
    )
    # September's own anomaly is listed; the other two (August, June) are the pointer's 2.
    assert "2 insights from other months are still new" in render_report(stored, "2026-09")


def test_projection_lists_range_and_assumptions(stored):
    projection = render_report(stored).split("PROJECTION")[1]

    assert "Total  low +578.268 TND  expected +1,440.282 TND  high +2,447.847 TND" in projection
    assert "- This is net cash flow" in projection
    assert "Recurring transfers are counted as cash out" in projection


def test_dismissed_are_left_out_and_accepted_are_marked(stored):
    anomaly = next(i for i in list_insights(stored) if i.type == "anomaly")
    price = next(i for i in list_insights(stored) if i.type == "price_change")
    set_status(stored, anomaly.short_id, "dismissed", now=NOW)
    set_status(stored, price.short_id, "accepted", "known rise", now=NOW)

    september = render_report(stored, "2026-09")
    august = render_report(stored, "2026-08")

    assert "MEUBLES CARTHAGE" not in _section(september, "ANOMALIES")
    assert "ANOMALIES IN 2026-09\n  none" in september
    assert f"[{price.short_id} accepted]" in august
    assert "note: known rise" in august


def test_every_event_line_ends_with_its_short_id(stored):
    anomaly = next(i for i in list_insights(stored) if i.type == "anomaly")

    assert f"[{anomaly.short_id}]" in render_report(stored, "2026-09")


def test_is_deterministic_and_reads_no_clock(stored):
    assert render_report(stored, "2026-09") == render_report(stored, "2026-09")
    assert "2027-01-05" not in render_report(stored)  # the run's wall-clock time is not shown


def test_month_without_data(stored):
    report = render_report(stored, "2025-03")

    assert "no transactions in this month" in report
    assert "PRICE CHANGES IN 2025-03\n  none" in report


def test_errors(db_conn, stored):
    with pytest.raises(ReportError, match="2026-12"):
        render_report(stored, "12/2026")


def test_no_analysis_yet(db_conn):
    with pytest.raises(ReportError, match="ayin analyze"):
        render_report(db_conn)

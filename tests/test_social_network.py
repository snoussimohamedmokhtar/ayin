from datetime import date, datetime

import pytest
from factories import socev

from ayin.analysis.social.network import complete_months, network_growth

AS_OF = date(2026, 12, 31)


def months_of(stream, counts, *, start=(2025, 1)):
    """`counts[i]` records added on the 10th of month i, plus a closing record far later."""
    out = []
    year, month = start
    for count in counts:
        for k in range(count):
            out.append(socev(stream, datetime(year, month, 10, 12, k % 60), f"{k}"))
        month += 1
        if month == 13:
            year, month = year + 1, 1
    out.append(socev(stream, datetime(year, month, 5, 12, 0), "tail"))
    return out


def run(events, **kw):
    return network_growth(events, as_of=AS_OF, **kw)


def only(findings, stream):
    return [f for f in findings if stream in f.numbers.get("stream", f.numbers.get("analysis", ""))]


def test_complete_months_skip_the_first_partial_month_and_the_last_open_one():
    months = complete_months(date(2025, 1, 15), date(2025, 6, 14))

    assert [m.month for m in months] == [2, 3, 4, 5]
    assert complete_months(date(2025, 2, 1), date(2025, 2, 28)) == [date(2025, 2, 1)]
    assert complete_months(date(2025, 12, 31), date(2026, 2, 28)) == [
        date(2026, 1, 1),
        date(2026, 2, 1),
    ]


@pytest.mark.parametrize(
    ("recent", "trend"), [(10, "steady"), (13, "up"), (12, "steady"), (7, "down"), (8, "steady")]
)
def test_thirty_percent_threshold(recent, trend):
    counts = [10] * 9 + [recent] * 3
    (finding,) = only(run(months_of("followers", counts)), "followers")

    assert finding.type == "social_network_growth" and finding.numbers["trend"] == trend


def test_numbers_and_wording():
    counts = [10] * 9 + [20] * 3
    (finding,) = only(run(months_of("followers", counts)), "followers")
    n = finding.numbers

    assert n["recent_mean_added_per_month"] == 20.0 and n["baseline_mean_added_per_month"] == 10.0
    assert len(n["baseline_months"]) == 6 and len(n["recent_months"]) == 3
    assert n["window"] == "2025-02..2025-12"
    assert "Followers added per month is up: on average 20.0" in finding.summary
    assert "snapshot" in " ".join(finding.assumptions)


def test_each_list_has_its_own_window():
    a = months_of("followers", [10] * 14)
    b = months_of("following", [4] * 9, start=(2026, 2))
    findings = run(a + b)

    assert {f.numbers["stream"] for f in findings} == {"followers", "following"}
    windows = {f.numbers["stream"]: f.numbers["window"] for f in findings}
    assert windows["followers"] != windows["following"]


def test_below_six_complete_months_gives_insufficient_data_with_counts():
    (finding,) = only(run(months_of("followers", [10] * 6)), "followers")

    assert finding.type == "insufficient_data"
    assert finding.numbers["have"]["complete_months"] == 5
    assert finding.numbers["need"] == {"complete_months": 6}
    assert finding.numbers["analysis"] == "social_network_growth_followers"


def test_empty_months_count_as_zero():
    counts = [10] * 9 + [0, 0, 0]
    (finding,) = only(run(months_of("followers", counts)), "followers")

    assert finding.numbers["trend"] == "down"
    assert finding.numbers["recent_mean_added_per_month"] == 0.0


def test_no_records_no_findings():
    assert run([]) == []


def test_other_streams_are_ignored():
    events = months_of("followers", [10] * 12)
    noise = months_of("views", [50] * 12)

    assert run(events)[0].numbers == run(events + noise)[0].numbers


def test_the_fake_export_gets_a_finding_per_list(social_events):
    findings = network_growth(social_events, as_of=AS_OF)

    assert [f.numbers.get("stream") for f in findings] == ["followers", "following"]
    assert all(f.type == "social_network_growth" for f in findings)
    assert all(f.numbers["window"].count("..") == 1 for f in findings)

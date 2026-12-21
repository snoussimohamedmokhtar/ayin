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


def views_at(*days):
    return [socev("views", datetime(*day, 12, 0), "v") for day in days]


def test_a_list_that_stopped_growing_counts_zero_up_to_the_export_end():
    followers = months_of("followers", [10] * 6)  # Jan-Jun 2025, one more on 2025-07-05
    export = views_at((2025, 12, 15), (2026, 1, 20))
    (finding,) = only(run(followers + export), "followers")
    n = finding.numbers

    assert n["window"] == "2025-02..2025-12"
    assert n["recent_months"] == ["2025-10", "2025-11", "2025-12"]
    assert n["recent_mean_added_per_month"] == 0.0 and n["trend"] == "down"
    assert n["export_end"] == "2026-01-20" and n["last_addition"] == "2025-07-05"
    assert n["no_new_since"] == "2025-07-05"
    assert "No new followers since 2025-07-05." in finding.summary


def test_no_quiet_line_while_additions_are_recent():
    (finding,) = only(run(months_of("followers", [10] * 12)), "followers")

    assert finding.numbers["no_new_since"] is None
    assert "No new" not in finding.summary


def test_the_quiet_line_needs_more_than_sixty_days():
    followers = months_of("followers", [10] * 9)  # last addition 2025-10-05
    sixty = only(run(followers + views_at((2025, 12, 4))), "followers")[0]
    sixty_one = only(run(followers + views_at((2025, 12, 5))), "followers")[0]

    assert sixty.numbers["no_new_since"] is None
    assert sixty_one.numbers["no_new_since"] == "2025-10-05"


def test_each_list_ends_at_the_export_end_not_at_its_own_last_record():
    both = months_of("followers", [10] * 12) + months_of("following", [4] * 8)
    both += views_at((2026, 3, 10))
    by_stream = {f.numbers["stream"]: f for f in run(both)}

    assert by_stream["followers"].numbers["window"].endswith("..2026-02")
    assert by_stream["following"].numbers["window"].endswith("..2026-02")
    assert by_stream["following"].numbers["recent_mean_added_per_month"] == 0.0


def test_ten_additions_are_needed_across_the_two_periods():
    nine = only(run(months_of("followers", [1] * 12)), "followers")[0]
    ten = only(run(months_of("followers", [1] * 11 + [2])), "followers")[0]

    assert nine.type == "insufficient_data"
    assert nine.numbers["analysis"] == "social_network_growth_followers"
    assert nine.numbers["have"] == {
        "additions_in_recent_and_baseline_months": 9,
        "complete_months": 11,
    }
    assert nine.numbers["need"] == {"additions_in_recent_and_baseline_months": 10}
    assert ten.type == "social_network_growth"


def test_the_minimum_additions_is_a_parameter():
    events = months_of("followers", [1] * 12)

    assert only(run(events, min_additions=9), "followers")[0].type == "social_network_growth"


# --- "no new ... since" also when there is not enough data -------------------------------------


def with_export_end(events, day):
    """The same events plus a view on `day`: the export is known to run until then."""
    return [*events, socev("views", datetime(day.year, day.month, day.day, 12), "end")]


@pytest.mark.parametrize("stream", ["followers", "following"])
def test_few_months_still_say_when_nothing_new_was_added(stream):
    events = with_export_end(months_of(stream, [10] * 3), date(2026, 12, 11))  # last add 2025-04-05

    (finding,) = only(run(events), stream)

    assert finding.type == "insufficient_data"
    assert finding.numbers["no_new_since"] == "2025-04-05"
    assert finding.summary.endswith(f" No new {stream} since 2025-04-05.")


def test_too_few_additions_still_say_when_nothing_new_was_added():
    events = with_export_end(months_of("followers", [1] * 12), date(2026, 12, 11))

    (finding,) = only(run(events), "followers")

    assert finding.type == "insufficient_data"
    assert "additions in recent and baseline months" in finding.summary
    assert finding.summary.endswith(" No new followers since 2026-01-05.")


def test_a_recent_addition_adds_no_line():
    events = with_export_end(months_of("followers", [10] * 3), date(2025, 5, 20))  # 45 days

    (finding,) = only(run(events), "followers")

    assert finding.type == "insufficient_data"
    assert finding.numbers["no_new_since"] is None
    assert "No new" not in finding.summary


def test_the_threshold_is_more_than_sixty_days():
    exactly = with_export_end(months_of("followers", [10] * 3), date(2025, 6, 4))  # 60 days
    over = with_export_end(months_of("followers", [10] * 3), date(2025, 6, 5))  # 61 days

    assert "No new" not in only(run(exactly), "followers")[0].summary
    assert "No new followers since 2025-04-05" in only(run(over), "followers")[0].summary


def test_the_fingerprint_does_not_depend_on_the_line():
    a = only(run(with_export_end(months_of("followers", [10] * 3), date(2025, 5, 20))), "followers")
    b = only(
        run(with_export_end(months_of("followers", [10] * 3), date(2026, 12, 11))), "followers"
    )

    assert a[0].fingerprint == b[0].fingerprint

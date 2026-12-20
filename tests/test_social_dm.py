from datetime import date, datetime, timedelta

import pytest
from factories import socev

from ayin.analysis.social.dm import dm_rhythm

MONDAY = date(2026, 9, 7)
AS_OF = date(2026, 12, 31)


def week(i, *, sent=10, received=10, late=0, chats=2, unknown=0):
    """One week of messages: `late` of the sent ones at 23:30, spread over `chats` chats."""
    monday = MONDAY + timedelta(weeks=i)
    out = []
    for k in range(sent):
        hour, minute = (23, 30) if k < late else (15, k % 60)
        when = datetime.combine(monday + timedelta(days=k % 7), datetime.min.time())
        out.append(
            socev(
                "dm",
                when.replace(hour=hour, minute=minute),
                conversation=f"c{k % chats}",
                direction="sent",
            )
        )
    for k in range(received):
        when = datetime.combine(monday + timedelta(days=k % 7), datetime.min.time())
        out.append(
            socev(
                "dm",
                when.replace(hour=12, minute=k % 60),
                conversation=f"c{k % chats}",
                direction="received",
            )
        )
    for k in range(unknown):
        when = datetime.combine(monday + timedelta(days=k % 7), datetime.min.time())
        out.append(socev("dm", when.replace(hour=9, minute=k), conversation="c0", direction=None))
    return out


def build(n_weeks, **by_week):
    """weeks 0..n_weeks-1; kwargs may be callables of the week index."""
    events = []
    for i in range(n_weeks):
        kw = {k: (v(i) if callable(v) else v) for k, v in by_week.items()}
        events += week(i, **kw)
    events.append(
        socev(
            "dm",
            datetime.combine(MONDAY + timedelta(weeks=n_weeks), datetime.min.time()),
            conversation="c0",
            direction="sent",
        )
    )
    return events


def run(events, **kw):
    return dm_rhythm(events, as_of=AS_OF, **kw)


def test_steady_weeks_are_steady():
    (finding,) = run(build(12))

    assert finding.type == "social_dm_rhythm" and finding.numbers["trend"] == "steady"
    assert finding.numbers["recent_sent_percent"] == 50.0


@pytest.mark.parametrize(
    ("late", "trend"), [(2, "steady"), (3, "steady"), (4, "up"), (1, "steady"), (0, "down")]
)
def test_late_night_share_of_sent_uses_ten_points(late, trend):
    # baseline: 2 of 20 sent late (10%); recent: late of 20 -> late*5 %
    (finding,) = run(build(12, sent=20, late=lambda i: 2 if i < 8 else late))

    assert finding.numbers["late_night_trend"] == trend


def test_late_night_down():
    (finding,) = run(build(12, sent=20, late=lambda i: 10 if i < 8 else 0))

    assert finding.numbers["late_night_trend"] == "down"
    assert finding.numbers["baseline_late_night_share_of_sent_percent"] == 50.0


def test_sent_balance_shift():
    (finding,) = run(build(12, sent=lambda i: 10 if i < 8 else 20, received=10))

    assert finding.numbers["sent_ratio_trend"] == "up"
    assert finding.numbers["recent_sent_percent"] == pytest.approx(66.7, abs=0.1)
    assert finding.numbers["baseline_sent_percent"] == 50.0


@pytest.mark.parametrize(("chats", "trend"), [(2, "steady"), (3, "up"), (1, "down")])
def test_active_chats_per_week_use_twenty_percent(chats, trend):
    (finding,) = run(build(12, chats=lambda i: 2 if i < 8 else chats))

    assert finding.numbers["conversations_trend"] == trend


def test_unknown_direction_is_excluded_and_counted():
    clean = run(build(12))[0]
    noisy = run(build(12, unknown=5))[0]

    assert noisy.numbers["messages_with_unknown_direction"] == 60
    assert noisy.numbers["recent_sent_percent"] == clean.numbers["recent_sent_percent"]
    assert "60 messages with unknown direction" in noisy.summary


def test_wording_and_numbers():
    (finding,) = run(build(12, sent=20, late=lambda i: 2 if i < 8 else 10))

    assert finding.numbers["trend"] == "changed"
    assert "late-night share of sent messages 50% against 10% (up)" in finding.summary
    assert finding.numbers["recent_sent_messages"] == 80
    assert finding.numbers["window"] == "2026-W37..2026-W48"


def test_too_few_sent_messages_gives_insufficient_data_with_counts():
    (finding,) = run(build(12, sent=1, received=10))

    assert finding.type == "insufficient_data"
    assert finding.numbers["analysis"] == "social_dm_rhythm_dm"
    assert finding.numbers["have"]["sent_messages_in_recent_weeks"] == 4
    assert finding.numbers["need"] == {"sent_messages_per_period": 20}


def test_too_few_weeks_gives_insufficient_data():
    (finding,) = run(build(6))

    assert finding.type == "insufficient_data"
    assert finding.numbers["have"] == {"complete_weeks": 6}
    assert finding.numbers["need"] == {"complete_weeks": 8}


def test_other_streams_are_ignored():
    events = build(12)
    noise = [socev("views", datetime(2026, 10, 1, 3, k)) for k in range(30)]

    assert run(events)[0].numbers == run(events + noise)[0].numbers


def test_no_messages_no_findings():
    assert run([]) == []


def test_deterministic():
    events = build(12, late=lambda i: i % 3)

    assert run(events) == run(events)


def test_the_fake_export_is_accounted_for(social_events):
    from ayin.generators.fake_tiktok import build_export

    _, truth = build_export()
    (finding,) = dm_rhythm(social_events, as_of=AS_OF, min_sent_per_period=1)

    assert finding.type == "social_dm_rhythm"
    assert finding.numbers["messages_with_unknown_direction"] == truth.dm_unknown
    assert finding.numbers["recent_sent_messages"] + finding.numbers["baseline_sent_messages"] <= (
        truth.dm_sent
    )


def test_the_summary_lists_all_three_measures_also_when_steady():
    (finding,) = run(build(12, sent=20, received=20, late=2, chats=2))
    summary = finding.summary

    assert finding.numbers["trend"] == "steady"
    assert "late-night share of sent messages 10% against 10% (steady)" in summary
    assert "share of messages sent 50% against 50% (steady)" in summary
    assert "median active chats per week 2 against 2 (steady)" in summary


def test_the_summary_shows_values_and_trend_for_each_changed_measure():
    (finding,) = run(
        build(
            12, sent=lambda i: 10 if i < 8 else 20, received=10, chats=lambda i: 2 if i < 8 else 3
        )
    )

    assert "share of messages sent 67% against 50% (up)" in finding.summary
    assert "median active chats per week 3 against 2 (up)" in finding.summary
    assert "late-night share of sent messages 0% against 0% (steady)" in finding.summary

import json
from datetime import UTC, datetime, timedelta

import pytest
from cli_helpers import SAMPLES, ok
from factories import account_id

from ayin.social.stats import collect_gaps, render_gaps


def add(conn, stream, moments, platform="tiktok"):
    for i, moment in enumerate(moments):
        conn.execute(
            "INSERT INTO events (ts, tz_offset, ts_utc, ts_precision, source, type, dedup_key,"
            " source_file, metadata, account_id) VALUES"
            " (?, '+00:00', ?, 'second', 'social', ?, ?, 'f', ?, ?)",
            (
                moment.strftime("%Y-%m-%dT%H:%M:%S"),
                moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
                stream,
                f"{stream}{i}{moment}",
                json.dumps({"platform": platform, "stream": stream}),
                account_id(conn, platform),
            ),
        )
    conn.commit()


T0 = datetime(2026, 10, 1, 20, 0, 0, tzinfo=UTC)


def at(*seconds):
    return [T0 + timedelta(seconds=s) for s in seconds]


def test_gaps_and_sessions_by_hand(db_conn):
    # gaps (s): 60, 60, 600 (10 min), 60, 7200 (2 h), 0
    add(db_conn, "views", at(0, 60, 120, 720, 780, 7980, 7980))
    result = collect_gaps(db_conn, "views")

    assert result["records"] == 7 and result["gaps"] == 6 and result["zero_gaps"] == 1
    assert result["quantiles_seconds"] == {"p10": 0, "p50": 60, "p90": 7200, "p99": 7200}
    # gap limit 5 min: {0,60,120} {720,780} {7980,7980} -> 3 sessions of 3, 2, 1 estimated min
    assert result["sessions"][5] == {"sessions": 3, "median": 2, "p90": 3, "max": 3}
    # limit 10 min: the 600 s gap does not split ("more than the limit" splits)
    assert result["sessions"][10] == {"sessions": 2, "median": 1, "p90": 14, "max": 14}
    assert result["sessions"][30]["sessions"] == 2


def test_only_the_asked_stream_is_used(db_conn):
    add(db_conn, "views", at(0, 30))
    add(db_conn, "logins", at(0, 5000, 10000))

    assert collect_gaps(db_conn, "views")["records"] == 2
    assert collect_gaps(db_conn, "logins")["records"] == 3
    assert collect_gaps(db_conn, "views", "other")["records"] == 0


def test_one_record_and_none(db_conn):
    assert render_gaps(collect_gaps(db_conn, "views")) == "No views records yet."
    add(db_conn, "views", at(0))
    result = collect_gaps(db_conn, "views")

    assert result["gaps"] == 0 and "quantiles_seconds" not in result
    assert result["sessions"][5] == {"sessions": 1, "median": 1, "p90": 1, "max": 1}
    assert "1 records, 0 gaps" in render_gaps(result)


@pytest.mark.parametrize("count", [2, 50, 1000])
def test_many_records_stay_ordered_and_bounded(db_conn, count):
    add(db_conn, "views", [T0 + timedelta(seconds=7 * i * i) for i in range(count)])
    q = collect_gaps(db_conn, "views")["quantiles_seconds"]

    assert q["p10"] <= q["p50"] <= q["p90"] <= q["p99"]


def test_render_shows_numbers_only(db_conn):
    add(db_conn, "views", at(0, 60, 7200))
    text = render_gaps(collect_gaps(db_conn, "views"))

    assert "gap limit 5 min: 2 sessions" in text and "p99" in text
    assert "2026" not in text and "20:" not in text


def test_cli_gaps_on_the_fake_export(data_dir, ayin):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    ok(ayin("social", "import", SAMPLES / "social" / "fake_tiktok.json"))
    out = ok(ayin("social", "stats", "--gaps"))

    assert out.startswith("views: 3,132 records, 3,131 gaps")
    for limit in (5, 10, 30):
        assert f"gap limit {limit} min:" in out
    sessions = [
        int(line.split(": ")[1].split(" ")[0].replace(",", ""))
        for line in out.splitlines()
        if "gap limit" in line
    ]
    assert sessions[0] >= sessions[1] >= sessions[2] >= 1
    assert "ZZ" not in out
    assert "2026" not in out
    logins = ok(ayin("social", "stats", "--gaps", "--stream", "logins"))
    assert logins.startswith("logins: 449 records")
    assert "No social events" not in ok(ayin("social", "stats"))

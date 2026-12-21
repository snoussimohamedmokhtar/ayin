"""Combined and per-account analysis, on fake data only."""

import hashlib
import json
import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from cli_helpers import ok
from factories import socev

from ayin import config
from ayin.analysis.findings import for_account
from ayin.analysis.pipeline import analyze
from ayin.analysis.system.data import load_system_events
from ayin.generators.fake_tiktok import SELF_NAME
from ayin.generators.fake_tiktok import build_export as build_social_export
from ayin.insights.store import list_insights

GOLDEN = json.loads((Path(__file__).parent / "golden_combined.json").read_text(encoding="utf-8"))


def digest(findings) -> dict[str, str]:
    out = {}
    for f in findings:
        payload = json.dumps(
            [
                f.type,
                f.numbers,
                f.summary,
                list(f.assumptions),
                f.period.start.isoformat(),
                f.period.end.isoformat(),
            ],
            sort_keys=True,
        )
        out[f.fingerprint] = hashlib.sha256(payload.encode()).hexdigest()[:16]
    return out


# --- the combined view is what it was before accounts existed ------------------------------------


def test_bank_findings_are_byte_for_byte_what_they_were(year_txns):
    findings = analyze(year_txns, as_of=max(t.day for t in year_txns))

    assert digest(findings) == GOLDEN["bank"]
    assert all(f.account is None for f in findings)


def test_system_findings_are_byte_for_byte_what_they_were(winlog_db):
    events = load_system_events(winlog_db)

    findings = analyze([], as_of=max(e.day for e in events), system_events=events)

    assert digest(findings) == GOLDEN["winlog"]


def test_social_findings_are_byte_for_byte_what_they_were(social_events):
    findings = analyze([], as_of=max(e.day for e in social_events), social_events=social_events)

    assert digest(findings) == GOLDEN["social"]
    assert all(f.account is None for f in findings)  # one account: no per-account findings


# --- per-account findings -----------------------------------------------------------------


def test_a_per_account_fingerprint_depends_on_the_label_only_through_the_identity(year_txns):
    finding = analyze(year_txns[:60], as_of=year_txns[59].day)[0]

    a, b = for_account(finding, "one"), for_account(finding, "two")

    assert len({finding.fingerprint, a.fingerprint, b.fingerprint}) == 3
    assert a.fingerprint == for_account(finding, "one").fingerprint  # stable
    assert (a.account, b.account, finding.account) == ("one", "two", None)
    assert a.numbers == finding.numbers and a.summary == finding.summary


def two_bank_accounts(year_txns):
    half = len(year_txns) // 2
    return [replace(t, account="bank-a" if i < half else "bank-b") for i, t in enumerate(year_txns)]


def test_two_bank_accounts_get_per_account_findings_and_the_same_combined_ones(year_txns):
    split = two_bank_accounts(year_txns)
    as_of = max(t.day for t in year_txns)

    findings = analyze(split, as_of=as_of)

    combined = [f for f in findings if f.account is None]
    assert digest(combined) == GOLDEN["bank"]  # the combined view ignores the split
    labels = {f.account for f in findings} - {None}
    assert labels == {"bank-a", "bank-b"}
    for label in labels:
        mine = [f for f in findings if f.account == label]
        assert mine
        assert {f.fingerprint for f in mine}.isdisjoint(GOLDEN["bank"])
    by_label = {label: {f.fingerprint for f in findings if f.account == label} for label in labels}
    assert by_label["bank-a"].isdisjoint(by_label["bank-b"])


def test_one_account_gets_no_per_account_findings(year_txns):
    single = [replace(t, account="bank-main") for t in year_txns]

    findings = analyze(single, as_of=max(t.day for t in year_txns))

    assert all(f.account is None for f in findings)
    assert digest(findings) == GOLDEN["bank"]


def test_system_events_are_split_by_account_too(winlog_db):
    events = load_system_events(winlog_db)
    split = [replace(e, account="pc-a" if i % 2 else "pc-b") for i, e in enumerate(events)]

    findings = analyze([], as_of=max(e.day for e in events), system_events=split)

    assert {f.account for f in findings} == {None, "pc-a", "pc-b"}


def dm_events(count_own: int):
    """Plenty of weeks of messages: some with the person's own accounts, some with others."""
    out = []
    for week in range(14):
        monday = date(2026, 9, 7) + timedelta(weeks=week)
        for k in range(30):
            at = datetime.combine(monday + timedelta(days=k % 7), datetime.min.time())
            own = k < (count_own if week >= 6 else 0)
            out.append(
                socev(
                    "dm",
                    at.replace(hour=15, minute=k),
                    conversation=f"c{k % 3}",
                    direction="sent" if k % 2 else "received",
                    account="tt-a",
                    platform="tiktok",
                    own_dm=own,
                )
            )
    out.append(
        socev(
            "dm",
            datetime(2026, 12, 25, 12),
            conversation="c0",
            direction="sent",
            account="tt-a",
            platform="tiktok",
        )
    )
    return out


def dm_finding(findings, account=None):
    found = [f for f in findings if f.type == "social_dm_rhythm" and f.account == account]
    assert len(found) == 1
    return found[0]


def test_messages_between_own_accounts_are_left_out_and_counted():
    events = dm_events(count_own=10)
    as_of = date(2026, 12, 31)

    findings = analyze([], as_of=as_of, social_events=events)

    combined = dm_finding(findings)
    own = sum(e.own_dm for e in events)
    assert own > 0
    assert combined.numbers["messages_with_own_accounts_left_out"] == own
    assert f"{own} messages with the person's own other accounts were left out" in combined.summary
    # exactly the numbers of an analysis that never saw those messages
    without = [e for e in events if not e.own_dm]
    plain = dm_finding(analyze([], as_of=as_of, social_events=without))
    expected = dict(combined.numbers)
    del expected["messages_with_own_accounts_left_out"]
    assert expected == plain.numbers
    assert combined.fingerprint == plain.fingerprint


def test_with_no_own_messages_the_dm_finding_is_unchanged():
    events = dm_events(count_own=0)

    findings = analyze([], as_of=date(2026, 12, 31), social_events=events)

    assert "messages_with_own_accounts_left_out" not in dm_finding(findings).numbers
    assert "own other accounts" not in dm_finding(findings).summary


def test_a_per_account_view_keeps_messages_with_own_accounts():
    one = dm_events(count_own=10)
    two = [replace(e, account="tt-b", dedup_key=e.dedup_key + "b", own_dm=False) for e in one]

    findings = analyze([], as_of=date(2026, 12, 31), social_events=[*one, *two])

    mine = dm_finding(findings, "tt-a")
    assert "messages_with_own_accounts_left_out" not in mine.numbers
    assert "messages_with_own_accounts_left_out" in dm_finding(findings).numbers


# --- end to end ------------------------------------------------------------------------------


@pytest.fixture
def two_tiktoks(data_dir, ayin, tmp_path):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    doc, _ = build_social_export()
    text = json.dumps(doc)
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    first.write_text(text, encoding="utf-8")
    renamed = text.replace(SELF_NAME.upper(), "ZZUSERSELFTWO").replace(SELF_NAME, "ZZUSERselftwo")
    second.write_text(renamed, encoding="utf-8")
    ok(ayin("social", "import", first, "--account", "tt-a"))
    ok(ayin("social", "import", second, "--account", "tt-b"))
    return data_dir


def database(data_dir) -> sqlite3.Connection:
    conn = sqlite3.connect(data_dir / config.DATABASE_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def test_analyze_stores_combined_and_per_account_insights(two_tiktoks, ayin):
    ok(ayin("analyze"))
    conn = database(two_tiktoks)

    stored = conn.execute("SELECT account, COUNT(*) FROM insights GROUP BY account").fetchall()
    counts = {r[0]: r[1] for r in stored}
    assert set(counts) == {None, "tt-a", "tt-b"}
    assert counts["tt-a"] == counts["tt-b"]  # the same activity under two identities
    fingerprints = [r[0] for r in conn.execute("SELECT fingerprint FROM insights")]
    assert len(fingerprints) == len(set(fingerprints))
    evidence = {r[0] for r in conn.execute("SELECT DISTINCT account FROM insight_evidence")}
    assert {"tt-a", "tt-b"} <= evidence


def test_the_combined_report_is_unchanged_by_the_split_and_by_account_adds_blocks(
    two_tiktoks, ayin
):
    ok(ayin("analyze"))

    plain = ok(ayin("report"))
    split = ok(ayin("report", "--by-account"))

    assert "ACCOUNT tt-a" not in plain and "ACCOUNT tt-b" not in plain
    assert split.startswith(plain.rstrip("\n"))
    assert "ACCOUNT tt-a" in split and "ACCOUNT tt-b" in split
    assert split.count("SOCIAL ACTIVITY IN") == 3  # combined, then one per account
    assert "ZZUSER" not in split


def test_reports_are_deterministic_by_account(two_tiktoks, ayin):
    ok(ayin("analyze"))

    assert ok(ayin("report", "--by-account")) == ok(ayin("report", "--by-account"))


def test_insights_list_shows_the_account_label_for_per_account_findings(two_tiktoks, ayin):
    ok(ayin("analyze"))

    listing = ok(ayin("insights", "list"))

    assert "[tt-a]" in listing and "[tt-b]" in listing
    assert "ZZUSER" not in listing


def test_a_single_account_report_says_there_is_nothing_per_account(data_dir, ayin):
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    from ayin.generators.fake_tiktok import generate

    export, _ = generate(data_dir.parent / "exp")
    ok(ayin("social", "import", export))
    ok(ayin("analyze"))

    out = ok(ayin("report", "--by-account"))

    assert "no platform has two or more accounts" in out
    assert (
        database(data_dir)
        .execute("SELECT COUNT(*) FROM insights WHERE account IS NOT NULL")
        .fetchone()[0]
        == 0
    )


def test_reviews_of_per_account_insights_survive_a_rerun(two_tiktoks, ayin):
    ok(ayin("analyze"))
    conn = database(two_tiktoks)
    fingerprint = conn.execute(
        "SELECT fingerprint FROM insights WHERE account = 'tt-a' LIMIT 1"
    ).fetchone()[0]
    ok(ayin("insights", "dismiss", fingerprint[:8], "--note", "mine"))

    ok(ayin("analyze"))

    row = (
        database(two_tiktoks)
        .execute("SELECT status, note FROM insights WHERE fingerprint = ?", (fingerprint,))
        .fetchone()
    )
    assert (row["status"], row["note"]) == ("dismissed", "mine")
    dismissed = list_insights(database(two_tiktoks), view="accounts", statuses=("dismissed",))
    assert [i.fingerprint for i in dismissed] == [fingerprint]

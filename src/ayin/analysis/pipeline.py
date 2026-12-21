"""Runs every analyzer over the same data, as of one date.

Each source's analyzers use the earlier of `as_of` and that source's last
day of data: a bank export or a log export ends when it was made, and
counting the days after it would invent missed payments or gaps. So adding
one source never changes another source's results.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ayin.analysis.anomalies import detect_anomalies
from ayin.analysis.cashflow import project_cashflow
from ayin.analysis.checkin import checkin_associations
from ayin.analysis.data import Txn
from ayin.analysis.findings import Finding, for_account
from ayin.analysis.recurring import detect_recurring
from ayin.analysis.social import analyze_social
from ayin.analysis.social.data import SocialEvent
from ayin.analysis.summary import monthly_summary
from ayin.analysis.system.crashes import recurring_crashes
from ayin.analysis.system.data import SysEvent
from ayin.analysis.system.late_night import late_night
from ayin.analysis.system.rhythm import rhythm_drift
from ayin.analysis.system.sessions import system_usage, usage_gaps
from ayin.analysis.system.shutdowns import unexpected_shutdowns
from ayin.checkins import Checkin

BANK = "bank"
SYSTEM = "system"


@dataclass(frozen=True)
class SourceCoverage:
    """What one source contributed to a run."""

    name: str  # the source label stored on events, e.g. 'bank_csv', 'winlog'
    data_start: date
    data_end: date
    count: int
    as_of: date  # the date this source's analyzers actually used


def transactions_as_of(txns: list[Txn], as_of: date) -> list[Txn]:
    return [t for t in txns if t.day <= as_of]


def system_events_as_of(events: list[SysEvent], as_of: date) -> list[SysEvent]:
    return [e for e in events if e.day <= as_of]


def social_events_as_of(events: list[SocialEvent], as_of: date) -> list[SocialEvent]:
    return [e for e in events if e.day <= as_of]


def checkins_as_of(checkins: list[Checkin], as_of: date) -> list[Checkin]:
    return [c for c in checkins if c.day <= as_of]


def coverage(
    txns: list[Txn],
    system_events: list[SysEvent],
    social_events: list[SocialEvent] = (),
    checkins: list[Checkin] = (),
    *,
    as_of: date,
) -> list[SourceCoverage]:
    """Per source label, the visible data range, count and effective as-of date.

    Each social stream is its own source ('social:views'): they cover very different spans.
    """
    days_by_source: dict[str, list[date]] = {}
    for item in [
        *transactions_as_of(txns, as_of),
        *system_events_as_of(system_events, as_of),
        *social_events_as_of(list(social_events), as_of),
        *checkins_as_of(list(checkins), as_of),
    ]:
        days_by_source.setdefault(getattr(item, "coverage_name", item.source), []).append(item.day)
    return [
        SourceCoverage(name, min(days), max(days), len(days), min(as_of, max(days)))
        for name, days in sorted(days_by_source.items())
    ]


def _bank_findings(visible: list[Txn], as_of: date) -> list[Finding]:
    if not visible:
        return []
    bank_as_of = min(as_of, max(t.day for t in visible))
    return [
        *monthly_summary(visible),
        *detect_recurring(visible, as_of=bank_as_of),
        *detect_anomalies(visible),
        *project_cashflow(visible, as_of=bank_as_of),
    ]


def _system_findings(events: list[SysEvent], as_of: date) -> list[Finding]:
    if not events:
        return []
    system_as_of = min(as_of, max(e.day for e in events))
    return [
        *system_usage(events, as_of=system_as_of),
        *usage_gaps(events, as_of=system_as_of),
        *late_night(events, as_of=system_as_of),
        *unexpected_shutdowns(events, as_of=system_as_of),
        *recurring_crashes(events, as_of=system_as_of),
        *rhythm_drift(events, as_of=system_as_of),
    ]


def _by_label(items: list) -> dict[str, list]:
    """Items grouped by account label; empty unless there are two or more accounts."""
    labelled: dict[str, list] = {}
    for item in items:
        labelled.setdefault(item.account, []).append(item)
    return labelled if len(labelled) >= 2 else {}


def _per_account(
    visible: list[Txn], events: list[SysEvent], social: list[SocialEvent], as_of: date
) -> list[Finding]:
    """The same analyzers over each account alone, for platforms with two or more accounts
    (that have data). A platform with one account gets nothing here: it is the combined view."""
    found: list[Finding] = []
    for label, items in sorted(_by_label(visible).items()):
        found += [for_account(f, label) for f in _bank_findings(items, as_of)]
    for label, items in sorted(_by_label(events).items()):
        found += [for_account(f, label) for f in _system_findings(items, as_of)]
    platforms = sorted({e.platform for e in social})
    for platform in platforms:
        mine = [e for e in social if e.platform == platform]
        for label, items in sorted(_by_label(mine).items()):
            # messages between the person's own accounts count here: they are this account's
            found += [for_account(f, label) for f in analyze_social(items, as_of=as_of)]
    return found


def analyze(
    txns: list[Txn],
    *,
    as_of: date,
    system_events: list[SysEvent] = (),
    social_events: list[SocialEvent] = (),
    checkins: list[Checkin] = (),
) -> list[Finding]:
    """All findings, in a fixed analyzer order. Data after `as_of` is ignored.

    Every analyzer first runs over all accounts together (the default view). Direct messages
    between the person's own accounts are left out of that combined view, and counted. Then, for
    each platform with two or more accounts, over each account alone (findings with `account`).
    """
    visible = transactions_as_of(txns, as_of)
    events = system_events_as_of(list(system_events), as_of)
    social_all = social_events_as_of(list(social_events), as_of)
    findings: list[Finding] = [*_bank_findings(visible, as_of), *_system_findings(events, as_of)]
    social = [e for e in social_all if not e.own_dm]
    if social:
        # each stream uses its own as-of
        findings += analyze_social(social, as_of=as_of, own_left_out=len(social_all) - len(social))
    visible_checkins = checkins_as_of(list(checkins), as_of)
    if visible_checkins:
        findings += checkin_associations(social, visible_checkins, as_of=as_of)
    findings += _per_account(visible, events, social_all, as_of)
    return findings

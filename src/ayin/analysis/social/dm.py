"""Rhythm of direct messages: late-night sending, sent-vs-received balance, active chats.

Only counts, times and keyed conversation hashes are used, never message text. Messages whose
direction is unknown are left out of the share and the balance, and counted.
"""

from __future__ import annotations

import statistics
from datetime import date, timedelta

from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.periods import Period
from ayin.analysis.social.common import (
    is_night,
    split_weeks,
    stream_window,
    week_end,
    window_text,
)
from ayin.analysis.social.data import SocialEvent
from ayin.analysis.timeline import (
    insufficient_data,
    sample_evidence,
    trend_points,
    trend_ratio,
    week_key,
)


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def dm_rhythm(
    events: list[SocialEvent],
    *,
    as_of: date,
    stream: str = "dm",
    recent_weeks: int = 4,
    baseline_weeks: int = 8,
    min_baseline_weeks: int = 4,
    min_sent_per_period: int = 20,
    share_points: float = 10.0,
    conversations_change: float = 0.20,
    own_left_out: int = 0,
) -> list[Finding]:
    """Last weeks of direct messages against the weeks before, over three measures."""
    window = stream_window(events, stream, as_of)
    if window is None:
        return []
    split = split_weeks(
        window.weeks, recent=recent_weeks, baseline=baseline_weeks, min_baseline=min_baseline_weeks
    )

    def inside(weeks: list[date]) -> list[SocialEvent]:
        wanted = set(weeks)
        return [e for e in window.events if _monday(e.day) in wanted]

    unknown = sum(1 for e in window.events if e.direction not in ("sent", "received"))
    if split is not None:
        recent, baseline = split
        r_all, b_all = inside(recent), inside(baseline)
        r_sent = [e for e in r_all if e.direction == "sent"]
        b_sent = [e for e in b_all if e.direction == "sent"]
    if split is None or min(len(r_sent), len(b_sent)) < min_sent_per_period:
        return [
            insufficient_data(
                f"social_dm_rhythm_{stream}",
                "the rhythm of direct messages",
                period=Period(window.first_day, window.as_of),
                have=(
                    {"complete_weeks": len(window.weeks)}
                    if split is None
                    else {
                        "sent_messages_in_recent_weeks": len(r_sent),
                        "sent_messages_in_baseline_weeks": len(b_sent),
                        "complete_weeks": len(window.weeks),
                    }
                ),
                need=(
                    {"complete_weeks": recent_weeks + min_baseline_weeks}
                    if split is None
                    else {"sent_messages_per_period": min_sent_per_period}
                ),
            )
        ]

    def late_share(sent: list[SocialEvent]) -> float:
        return 100 * sum(is_night(e.local.hour) for e in sent) / len(sent)

    def sent_share(all_events: list[SocialEvent]) -> float:
        sent = sum(e.direction == "sent" for e in all_events)
        received = sum(e.direction == "received" for e in all_events)
        return 100 * sent / (sent + received)

    def chats_per_week(weeks: list[date], all_events: list[SocialEvent]) -> float:
        seen: dict[date, set[str]] = {w: set() for w in weeks}
        for e in all_events:
            if e.conversation:
                seen[_monday(e.day)].add(e.conversation)
        return statistics.median(len(v) for v in seen.values())

    late_r, late_b = late_share(r_sent), late_share(b_sent)
    bal_r, bal_b = sent_share(r_all), sent_share(b_all)
    chats_r, chats_b = chats_per_week(recent, r_all), chats_per_week(baseline, b_all)
    late_trend = trend_points(late_r, late_b, share_points)
    bal_trend = trend_points(bal_r, bal_b, share_points)
    chats_trend = trend_ratio(chats_r, chats_b, conversations_change)
    overall = "steady" if late_trend == bal_trend == chats_trend == "steady" else "changed"
    summary_change = (
        f"late-night share of sent messages {late_r:.0f}% against {late_b:.0f}% ({late_trend}); "
        f"share of messages sent {bal_r:.0f}% against {bal_b:.0f}% ({bal_trend}); "
        f"median active chats per week {chats_r:g} against {chats_b:g} ({chats_trend})"
    )
    own_numbers = {"messages_with_own_accounts_left_out": own_left_out} if own_left_out else {}
    own_note = (
        f" {own_left_out} messages with the person's own other accounts were left out."
        if own_left_out
        else ""
    )
    return [
        make_finding(
            "social_dm_rhythm",
            {"stream": stream, "as_of_week": week_key(recent[-1])},
            period=Period(recent[0], week_end(recent[-1])),
            currency=None,
            numbers={
                "stream": stream,
                "window": window_text(window.weeks),
                "trend": overall,
                "recent_weeks": [week_key(w) for w in recent],
                "baseline_weeks": [week_key(w) for w in baseline],
                "late_night_trend": late_trend,
                "recent_late_night_share_of_sent_percent": round(late_r, 1),
                "baseline_late_night_share_of_sent_percent": round(late_b, 1),
                "sent_ratio_trend": bal_trend,
                "recent_sent_percent": round(bal_r, 1),
                "baseline_sent_percent": round(bal_b, 1),
                "conversations_trend": chats_trend,
                "recent_median_active_chats_per_week": chats_r,
                "baseline_median_active_chats_per_week": chats_b,
                "recent_sent_messages": len(r_sent),
                "baseline_sent_messages": len(b_sent),
                "messages_with_unknown_direction": unknown,
                **own_numbers,
            },
            summary=(
                f"Direct messages, last {len(recent)} weeks "
                f"({week_key(recent[0])}..{week_key(recent[-1])}) against the {len(baseline)} "
                f"weeks before: {summary_change}. {unknown} messages with unknown direction "
                f"were left out of the shares.{own_note} Window {window_text(window.weeks)}."
            ),
            evidence=sample_evidence(r_sent),
            assumptions=(
                "Times are local; late-night is 23:00 to 05:00. Shares pool all messages of "
                "each period.",
                f"At least {min_sent_per_period} sent messages are needed in each period.",
                "Chats are keyed hashes of conversation names; message text is never read.",
            ),
        )
    ]

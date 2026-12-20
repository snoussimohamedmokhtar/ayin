"""How often the app seems to be opened, from login events, and whether logins line up with views.

Login events are probably app opens, but that is unverified: the wording is "login events
(likely app opens)". A diagnostic compares the share of view sessions that start within a few
minutes after a login with a chance level (the same session starts moved 3 hours earlier and
later), so a reader can see whether logins and viewing are linked at all.
"""

from __future__ import annotations

import bisect
import statistics
from collections import Counter
from datetime import date, timedelta

from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.periods import Period
from ayin.analysis.social.common import split_weeks, stream_window, week_end, window_text
from ayin.analysis.social.data import SocialEvent
from ayin.analysis.social.sessions import build_sessions
from ayin.analysis.timeline import insufficient_data, sample_evidence, trend_ratio, week_key


def _share_after_login(
    starts: list[float], logins: list[float], window_s: float, shift_s: float = 0.0
) -> float:
    """Percent of session starts (moved by shift_s) 0..window_s after some login."""
    hits = 0
    for start in starts:
        moved = start + shift_s
        i = bisect.bisect_right(logins, moved) - 1  # latest login at or before the start
        if i >= 0 and moved - logins[i] <= window_s:
            hits += 1
    return 100 * hits / len(starts)


def checking_frequency(
    events: list[SocialEvent],
    *,
    as_of: date,
    login_stream: str = "logins",
    view_stream: str = "views",
    session_gap_minutes: int = 10,
    link_window_minutes: int = 5,
    min_sessions: int = 30,
    chance_shift_hours: int = 3,
    link_points: float = 10.0,
    recent_weeks: int = 4,
    baseline_weeks: int = 8,
    min_baseline_weeks: int = 4,
    change: float = 0.20,
) -> list[Finding]:
    window = stream_window(events, login_stream, as_of)
    if window is None:
        return []
    split = split_weeks(
        window.weeks, recent=recent_weeks, baseline=baseline_weeks, min_baseline=min_baseline_weeks
    )
    if split is None:
        return [
            insufficient_data(
                f"social_checking_frequency_{login_stream}",
                f"{login_stream} events per week",
                period=Period(window.first_day, window.as_of),
                have={"complete_weeks": len(window.weeks), "events": len(window.events)},
                need={"complete_weeks": recent_weeks + min_baseline_weeks},
            )
        ]
    recent, baseline = split
    counts: Counter[date] = Counter(e.day - timedelta(days=e.day.weekday()) for e in window.events)
    r_med = statistics.median(counts[w] for w in recent)
    b_med = statistics.median(counts[w] for w in baseline)
    trend = trend_ratio(r_med, b_med, change)
    wording = {"up": "is up", "down": "is down", "steady": "is steady"}[trend]
    diagnostic = _diagnostic(
        events,
        window.weeks,
        window.events,
        as_of=as_of,
        view_stream=view_stream,
        gap=session_gap_minutes,
        link_s=link_window_minutes * 60,
        min_sessions=min_sessions,
        shift_s=chance_shift_hours * 3600,
        link_points=link_points,
    )
    if diagnostic["status"] == "ok":
        diag_text = (
            f"{diagnostic['share_percent']}% of {diagnostic['sessions']} view sessions start "
            f"within {link_window_minutes} min after a login event, against a chance level of "
            f"{diagnostic['chance_percent']}% ({diagnostic['link']})."
        )
    else:
        diag_text = (
            f"Login/view link not assessed: {diagnostic['sessions']} view sessions in the shared "
            f"window, {min_sessions} needed."
        )
    return [
        make_finding(
            "social_checking_frequency",
            {"stream": login_stream, "as_of_week": week_key(recent[-1])},
            period=Period(recent[0], week_end(recent[-1])),
            currency=None,
            numbers={
                "stream": login_stream,
                "window": window_text(window.weeks),
                "trend": trend,
                "recent_weeks": [week_key(w) for w in recent],
                "baseline_weeks": [week_key(w) for w in baseline],
                "recent_median_logins_per_week": r_med,
                "baseline_median_logins_per_week": b_med,
                "logins_by_week": {week_key(w): counts[w] for w in baseline + recent},
                "login_diagnostic": diagnostic,
            },
            summary=(
                f"Login events (likely app opens) per week {wording}: median {r_med:g} over the "
                f"last {len(recent)} weeks ({week_key(recent[0])}..{week_key(recent[-1])}), "
                f"against {b_med:g} over the {len(baseline)} weeks before. {diag_text} "
                f"Window {window_text(window.weeks)}."
            ),
            evidence=sample_evidence([e for e in window.events if e.day >= recent[0]]),
            assumptions=(
                "Login events are probably app opens; this is not verified.",
                "The login/view check uses only weeks present in both streams, sessions with a "
                f"{session_gap_minutes}-minute gap limit, and a chance level from session starts "
                f"moved {chance_shift_hours} hours earlier and later.",
            ),
        )
    ]


def _diagnostic(
    events: list[SocialEvent],
    login_weeks: list[date],
    login_events: list[SocialEvent],
    *,
    as_of: date,
    view_stream: str,
    gap: int,
    link_s: float,
    min_sessions: int,
    shift_s: float,
    link_points: float,
) -> dict:
    views = stream_window(events, view_stream, as_of)
    shared = sorted(set(login_weeks) & set(views.weeks)) if views else []
    sessions = (
        [s for s in build_sessions(views.events, gap) if s.week in set(shared)] if views else []
    )
    base = {
        "shared_weeks": len(shared),
        "sessions": len(sessions),
        "link_window_minutes": link_s / 60,
    }
    if len(sessions) < min_sessions:
        return {"status": "insufficient", **base}
    logins = sorted(e.utc.timestamp() for e in login_events)
    starts = [s.events[0].utc.timestamp() for s in sessions]
    share = _share_after_login(starts, logins, link_s)
    earlier = _share_after_login(starts, logins, link_s, -shift_s)
    later = _share_after_login(starts, logins, link_s, shift_s)
    chance = (earlier + later) / 2
    link = "above chance" if share - chance >= link_points else "not above chance"
    return {
        "status": "ok",
        **base,
        "share_percent": round(share, 1),
        "chance_percent": round(chance, 1),
        "chance_shifted_earlier_percent": round(earlier, 1),
        "chance_shifted_later_percent": round(later, 1),
        "points_above_chance": round(share - chance, 1),
        "link": link,
        "window": window_text(shared),
    }

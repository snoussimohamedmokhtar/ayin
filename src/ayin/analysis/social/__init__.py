"""Analyzers over imported social-media events (counts and times only, never content)."""

from __future__ import annotations

from datetime import date

from ayin.analysis.findings import Finding
from ayin.analysis.social.checking import checking_frequency
from ayin.analysis.social.data import SocialEvent
from ayin.analysis.social.dm import dm_rhythm
from ayin.analysis.social.late_night import late_night
from ayin.analysis.social.network import network_growth
from ayin.analysis.social.rewatch import rewatch
from ayin.analysis.social.rhythm import rhythm_drift
from ayin.analysis.social.sessions import sessions
from ayin.analysis.social.volume import daily_volume


def analyze_social(
    events: list[SocialEvent], *, as_of: date, own_left_out: int = 0
) -> list[Finding]:
    """All social findings in a fixed analyzer order. Each stream uses its own as-of date."""
    return [
        *daily_volume(events, as_of=as_of),
        *late_night(events, as_of=as_of),
        *rhythm_drift(events, as_of=as_of),
        *rewatch(events, as_of=as_of),
        *dm_rhythm(events, as_of=as_of, own_left_out=own_left_out),
        *sessions(events, as_of=as_of),
        *checking_frequency(events, as_of=as_of),
        *network_growth(events, as_of=as_of),
    ]

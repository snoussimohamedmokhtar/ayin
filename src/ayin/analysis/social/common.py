"""Windows and splits shared by the social analyzers.

Each analyzer stays inside the coverage of its own stream: its window runs from the stream's
first day to `min(as_of, the stream's last day)`, only complete ISO weeks count, and the last
day of data is treated as possibly partial (an export is made part-way through a day). Every
finding states the weeks it used.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from ayin.analysis.social.data import SocialEvent
from ayin.analysis.timeline import complete_weeks, week_key

NIGHT_START_HOUR = 23
NIGHT_END_HOUR = 5


@dataclass(frozen=True)
class StreamWindow:
    stream: str
    events: list[SocialEvent]  # this stream's events up to as_of, in time order
    first_day: date
    last_day: date  # the last day with data (as_of or earlier)
    as_of: date  # the date this stream's analysis uses
    weeks: list[date]  # Mondays of the complete weeks inside the window

    @property
    def period_start(self) -> date:
        return self.first_day

    def in_weeks(self, weeks: list[date]) -> list[SocialEvent]:
        wanted = set(weeks)
        return [e for e in self.events if _monday(e.day) in wanted]


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def stream_window(events: list[SocialEvent], stream: str, as_of: date) -> StreamWindow | None:
    """The stream's own window, or None if it has no events by `as_of`."""
    every = [e for e in events if e.stream == stream]
    own = [e for e in every if e.day <= as_of]
    if not own:
        return None
    first, last = min(e.day for e in own), max(e.day for e in own)
    effective = min(as_of, last)
    # Data that ends on `effective` may stop part-way through that day. If the stream goes on
    # after `as_of`, that day is complete.
    ends_there = effective == max(e.day for e in every)
    complete_through = effective - timedelta(days=1) if ends_there else effective
    return StreamWindow(
        stream,
        sorted(own, key=lambda e: (e.utc, e.dedup_key)),
        first,
        last,
        effective,
        complete_weeks(first, complete_through),
    )


def window_text(weeks: list[date]) -> str:
    return f"{week_key(weeks[0])}..{week_key(weeks[-1])}"


def split_weeks(
    weeks: list[date], *, recent: int, baseline: int, min_baseline: int
) -> tuple[list[date], list[date]] | None:
    """(recent weeks, baseline weeks before them), or None if there are too few weeks."""
    if len(weeks) < recent + min_baseline:
        return None
    return weeks[-recent:], weeks[:-recent][-baseline:]


def is_night(hour: int) -> bool:
    return hour >= NIGHT_START_HOUR or hour < NIGHT_END_HOUR


def week_end(monday: date) -> date:
    return monday + timedelta(days=6)

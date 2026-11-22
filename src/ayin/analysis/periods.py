"""Calendar helpers. Months are local-time months keyed 'YYYY-MM'."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Period:
    start: date
    end: date  # inclusive

    def __str__(self) -> str:
        if self.start == self.end:
            return self.start.isoformat()
        return f"{self.start.isoformat()}..{self.end.isoformat()}"


def month_key(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def month_period(key: str) -> Period:
    year, month = (int(part) for part in key.split("-"))
    last_day = calendar.monthrange(year, month)[1]
    return Period(date(year, month, 1), date(year, month, last_day))


def add_months(day: date, months: int) -> date:
    """Same day-of-month `months` later, clamped to the month's last day."""
    year, month0 = divmod(day.year * 12 + day.month - 1 + months, 12)
    last_day = calendar.monthrange(year, month0 + 1)[1]
    return date(year, month0 + 1, min(day.day, last_day))


def months_between(start: date, end: date) -> list[str]:
    keys = []
    current = date(start.year, start.month, 1)
    while current <= end:
        keys.append(month_key(current))
        current = add_months(current, 1)
    return keys


def complete_months(coverage: Period) -> list[str]:
    """Months lying entirely inside `coverage`."""
    return [
        key
        for key in months_between(coverage.start, coverage.end)
        if coverage.start <= month_period(key).start and month_period(key).end <= coverage.end
    ]

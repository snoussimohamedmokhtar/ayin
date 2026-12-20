"""Fake daily check-ins to go with the fake social export. Invented numbers only.

`planted=True` ties two things to the social data, both strong enough to be found:
  * mood on a day follows that day's number of views logged (same day);
  * energy on the NEXT day falls with a day's late-night share of views (next day).
`planted=False` makes mood and energy independent of the social data: a slow random drift
plus a weekend effect, so a test that confused weekday patterns with associations would
be fooled. Everything is seeded, so the same call always gives the same check-ins.
"""

from __future__ import annotations

import random
import statistics
from datetime import date, timedelta

from ayin.analysis.checkin.features import LATE_NIGHT_SHARE, VIEWS_LOGGED
from ayin.checkins import Checkin

PLANTED_SEED = 20260
NULL_SEED = 20261  # a fixed seed; tests also check the false-positive rate over many


def _z(values: dict[date, float]) -> dict[date, float]:
    mean = statistics.mean(values.values())
    spread = statistics.pstdev(values.values()) or 1.0
    return {day: (v - mean) / spread for day, v in values.items()}


def _score(value: float) -> int:
    return max(1, min(5, round(value)))


def fake_checkins(
    features: dict[date, dict[str, float]], *, planted: bool = True, seed: int | None = None
) -> list[Checkin]:
    """One check-in per day that has a views feature, with or without planted associations."""
    rng = random.Random((PLANTED_SEED if planted else NULL_SEED) if seed is None else seed)
    days = sorted(d for d, f in features.items() if VIEWS_LOGGED in f)
    views = _z({d: features[d][VIEWS_LOGGED] for d in days})
    late = _z({d: features[d][LATE_NIGHT_SHARE] for d in days if LATE_NIGHT_SHARE in features[d]})
    drift_mood = drift_energy = 0.0
    out = []
    for day in days:
        previous = day - timedelta(days=1)
        if planted:
            mood = 3 + 1.3 * views[day] + rng.gauss(0, 0.5)
            energy = 3 - 1.3 * late.get(previous, 0.0) + rng.gauss(0, 0.5)
        else:
            drift_mood = 0.9 * drift_mood + rng.gauss(0, 0.35)
            drift_energy = 0.9 * drift_energy + rng.gauss(0, 0.35)
            weekend = 0.6 if day.weekday() >= 5 else 0.0
            mood = 3 + drift_mood + weekend + rng.gauss(0, 0.6)
            energy = 3 + drift_energy - weekend / 2 + rng.gauss(0, 0.6)
        out.append(Checkin(day, _score(mood), _score(energy)))
    return out

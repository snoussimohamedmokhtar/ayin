"""Associations between daily social features and mood or energy (same day and next day).

Every pair is tested the same way: Spearman rho over days in complete calendar weeks, and a
block permutation test that shuffles whole weeks. A pair is reported only if |rho| is at least
`min_rho` and its p-value is within the Bonferroni limit, 0.05 divided by the number of pairs
tested. The words are "associated with"; nothing here says what causes what.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import date, timedelta

from ayin.analysis.checkin.features import FEATURES, LABELS, VIEWS_LOGGED, daily_features
from ayin.analysis.checkin.stats import (
    RANDOM_PERMUTATIONS,
    block_permutation_p,
    min_p_value,
    spearman,
    within_block_rho,
)
from ayin.analysis.findings import Finding, make_finding
from ayin.analysis.periods import Period
from ayin.analysis.social.data import SocialEvent
from ayin.analysis.timeline import insufficient_data, sample_evidence, week_key
from ayin.checkins import Checkin

OUTCOMES = ("mood", "energy")
LAGS = (0, 1)
ALPHA = 0.05
MIN_WEEKS_FOR_RESULT = 6  # 6 weeks is the first count where 0.05 / 20 can be reached


def _seed(*parts) -> int:
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode()).digest()
    return int.from_bytes(digest[:8], "big")


class Pair:
    """One tested pair: a feature against an outcome at a lag, over complete weeks."""

    __slots__ = ("feature", "outcome", "lag", "weeks", "x_blocks", "y_blocks", "days")

    def __init__(self, feature, outcome, lag, weeks, x_blocks, y_blocks, days):
        self.feature, self.outcome, self.lag = feature, outcome, lag
        self.weeks, self.x_blocks, self.y_blocks, self.days = weeks, x_blocks, y_blocks, days

    @property
    def n_days(self) -> int:
        return 7 * len(self.weeks)


def _pair_data(features, scores, feature, outcome, lag) -> Pair | None:
    """The days, grouped into complete Monday-to-Sunday weeks, where both sides exist."""
    by_week: dict[date, dict[date, tuple[float, float]]] = defaultdict(dict)
    for day, values in features.items():
        if feature not in values:
            continue
        score = scores.get(day + timedelta(days=lag))
        if score is not None:
            by_week[day - timedelta(days=day.weekday())][day] = (values[feature], score[outcome])
    weeks = sorted(w for w, days in by_week.items() if len(days) == 7)
    if not weeks:
        return None
    x_blocks = [[by_week[w][w + timedelta(days=i)][0] for i in range(7)] for w in weeks]
    y_blocks = [[by_week[w][w + timedelta(days=i)][1] for i in range(7)] for w in weeks]
    days = [w + timedelta(days=i) for w in weeks for i in range(7)]
    return Pair(feature, outcome, lag, weeks, x_blocks, y_blocks, days)


def _flat(blocks) -> list[float]:
    return [v for block in blocks for v in block]


def checkin_associations(
    events: list[SocialEvent],
    checkins: list[Checkin],
    *,
    as_of: date,
    min_days: int = 21,
    min_rho: float = 0.3,
    alpha: float = ALPHA,
    permutations: int = RANDOM_PERMUTATIONS,
    features: dict | None = None,
) -> list[Finding]:
    """`checkin_association` findings, a `checkin_summary`, or `insufficient_data`."""
    visible = [c for c in checkins if c.day <= as_of]
    if not visible:
        return []
    features = daily_features(events) if features is None else features
    scores = {c.day: {"mood": c.mood, "energy": c.energy} for c in visible}
    paired_days = sum(1 for c in visible if VIEWS_LOGGED in features.get(c.day, {}))

    pairs: list[Pair] = []
    for lag in LAGS:
        for outcome in OUTCOMES:
            for feature in FEATURES:
                pair = _pair_data(features, scores, feature, outcome, lag)
                if (
                    pair is not None
                    and pair.n_days >= min_days
                    and spearman(_flat(pair.x_blocks), _flat(pair.y_blocks)) is not None
                ):
                    pairs.append(pair)

    tested = len(pairs)
    limit = alpha / tested if tested else alpha
    best_weeks = max((len(p.weeks) for p in pairs), default=0)
    period = Period(visible[0].day, visible[-1].day)
    if tested == 0 or min_p_value(best_weeks, permutations) > limit:
        return [
            insufficient_data(
                "checkin_associations",
                "associations between check-ins and daily social features",
                period=period,
                have={
                    "check_ins": len(visible),
                    "paired_days": paired_days,
                    "complete_weeks": best_weeks,
                },
                need={"complete_weeks": MIN_WEEKS_FOR_RESULT, "paired_days": 42},
            )
        ]

    results = []
    for pair in pairs:
        rho, p = block_permutation_p(
            pair.x_blocks,
            pair.y_blocks,
            seed=_seed(pair.feature, pair.outcome, pair.lag),
            permutations=permutations,
        )
        results.append((pair, rho, p))
    passed = [(pair, rho, p) for pair, rho, p in results if abs(rho) >= min_rho and p <= limit]

    by_day = {c.day: c for c in visible}
    findings = [
        _association(pair, rho, p, tested=tested, limit=limit, by_day=by_day, min_rho=min_rho)
        for pair, rho, p in passed
    ]
    findings.append(
        _summary(results, passed, tested, limit, visible, paired_days, period, min_rho, min_days)
    )
    return findings


def _when(lag: int) -> str:
    return "on the same day" if lag == 0 else "the next day"


def _association(pair, rho, p, *, tested, limit, by_day, min_rho) -> Finding:
    within = within_block_rho(pair.x_blocks, pair.y_blocks)
    direction = "higher" if rho > 0 else "lower"
    slow = within is None or abs(within) < abs(rho) / 2
    outcome_days = [by_day[d + timedelta(days=pair.lag)] for d in pair.days]
    summary = (
        f"{pair.outcome.capitalize()} {_when(pair.lag)} is associated with "
        f"{LABELS[pair.feature]}: {pair.outcome} tends to be {direction} when "
        f"{LABELS[pair.feature]} is higher (rho {rho:+.2f} over {pair.n_days} paired days in "
        f"{len(pair.weeks)} complete weeks; permutation p = {p:.4f}, limit {limit:.4f} across "
        f"{tested} pairs tested). An association, not a cause."
    )
    if slow:
        summary += (
            " Within weeks the association is much weaker: a slow shift over the weeks "
            "may explain it."
        )
    return make_finding(
        "checkin_association",
        {"feature": pair.feature, "outcome": pair.outcome, "lag_days": pair.lag},
        period=Period(pair.days[0], pair.days[-1]),
        currency=None,
        numbers={
            "feature": pair.feature,
            "outcome": pair.outcome,
            "lag_days": pair.lag,
            "rho": round(rho, 3),
            "p_value": round(p, 5),
            "n_days": pair.n_days,
            "complete_weeks": len(pair.weeks),
            "tested_pairs": tested,
            "p_limit": round(limit, 5),
            "rho_within_weeks": None if within is None else round(within, 3),
            "weaker_within_weeks": slow,
            "min_rho": min_rho,
            "first_week": week_key(pair.weeks[0]),
            "last_week": week_key(pair.weeks[-1]),
        },
        summary=summary,
        evidence=sample_evidence(outcome_days),
        assumptions=(
            "Spearman rank correlation over days in complete Monday-to-Sunday weeks.",
            "The p-value comes from shuffling whole weeks of one series against the other, "
            f"and must be within 0.05 divided by the {tested} pairs tested (Bonferroni).",
            f"Daily features use days from 05:00 to 05:00 local time; |rho| must be at least "
            f"{min_rho}. An association does not say which one affects the other.",
        ),
    )


def _summary(results, passed, tested, limit, visible, paired_days, period, min_rho, min_days):
    weeks = max(len(pair.weeks) for pair, _, _ in results)
    found = len(passed)
    if found:
        outcome = f"{found} passed (|rho| at least {min_rho}, permutation p within {limit:.4f})"
    else:
        outcome = f"none passed (|rho| at least {min_rho}, permutation p within {limit:.4f})"
    return make_finding(
        "checkin_summary",
        {"scope": "all"},
        period=period,
        currency=None,
        numbers={
            "tested_pairs": tested,
            "associations": found,
            "check_ins": len(visible),
            "paired_days": paired_days,
            "most_complete_weeks": weeks,
            "p_limit": round(limit, 5),
            "min_rho": min_rho,
            "min_days": min_days,
            "pairs": [
                {
                    "feature": pair.feature,
                    "outcome": pair.outcome,
                    "lag_days": pair.lag,
                    "rho": round(rho, 3),
                    "p_value": round(p, 5),
                    "n_days": pair.n_days,
                }
                for pair, rho, p in results
            ],
        },
        summary=(
            f"{tested} pairs of daily social features and mood or energy (same day and next "
            f"day) were tested over {paired_days} paired days, up to {weeks} complete weeks: "
            f"{outcome}. Associations, not causes."
        ),
        evidence=(),
        assumptions=(
            "Each pair needs at least "
            f"{min_days} days in complete calendar weeks and a feature that varies.",
            "Pairs that cannot reach the Bonferroni limit with the weeks available are not "
            "reported at all.",
        ),
    )

"""Generates a FAKE 12-month bank dataset (Jan-Dec 2026) for samples/bank_year.

Same messy export format as fake_bank (read by the fake_bank_tn profile),
split into two overlapping files, with PLANTED patterns that the analysis
layer must find:
- a monthly subscription whose price increases in August,
- a one-off large expense,
- a month with no salary,
- a weekly habit (Saturdays, variable amount, two weeks skipped).

Run with: python -m ayin.generators.fake_bank_year
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from pathlib import Path

from ayin.generators.fake_bank import MERCHANTS, Txn, _write_csv

SEED = 2026
YEAR = 2026
PART1_END = date(YEAR, 7, 15)
PART2_START = date(YEAR, 7, 1)  # overlaps part 1 by two weeks

SALARY = ("Salaire Société", 3_200_000)  # 1st of each month...
MISSED_SALARY_MONTH = 6  # ...except June
SAVINGS = ("Virement Épargne", -300_000)  # 2nd, a transfer
RENT = ("Loyer Appartement", -900_000)  # 5th
SUBSCRIPTION_TEXT = "STREAMFLIX ABONNEMENT"  # 12th
SUBSCRIPTION_OLD, SUBSCRIPTION_NEW = -29_900, -34_900
SUBSCRIPTION_INCREASE = date(YEAR, 8, 12)
HABIT_TEXT = "Hammam El Bey"  # every Saturday, 15-20 TND
HABIT_SKIPPED = (date(YEAR, 4, 11), date(YEAR, 8, 15))
ONE_OFF = (date(YEAR, 9, 18), "MEUBLES CARTHAGE", -2_450_000)
# Guarantees the data covers Dec 31, so December counts as a complete month.
STATEMENT_END = (date(YEAR, 12, 31), "Café de la Place", -7_500)

SATURDAY = 5


def _generate_transactions() -> list[Txn]:
    rng = random.Random(SEED)
    txns: list[Txn] = []

    def add(day: date, description: str, amount_minor: int) -> None:
        txns.append(Txn(day, f"Y{len(txns) + 1:05d}", description, amount_minor))

    day = date(YEAR, 1, 1)
    while day.year == YEAR:
        if day.day == 1 and day.month != MISSED_SALARY_MONTH:
            add(day, *SALARY)
        if day.day == 2:
            add(day, *SAVINGS)
        if day.day == 5:
            add(day, *RENT)
        if day.day == 12:
            amount = SUBSCRIPTION_NEW if day >= SUBSCRIPTION_INCREASE else SUBSCRIPTION_OLD
            add(day, SUBSCRIPTION_TEXT, amount)
        if day.weekday() == SATURDAY and day not in HABIT_SKIPPED:
            add(day, HABIT_TEXT, -rng.randint(15_000, 20_000))
        if day == ONE_OFF[0]:
            add(day, ONE_OFF[1], ONE_OFF[2])
        for _ in range(rng.randint(0, 2)):
            add(day, rng.choice(MERCHANTS), -rng.randint(5_000, 80_000))
        if day == STATEMENT_END[0]:
            add(day, STATEMENT_END[1], STATEMENT_END[2])
        day += timedelta(days=1)

    return txns


def generate_year(out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    txns = _generate_transactions()

    path1 = out_dir / "fake_bank_year_part1.csv"
    path2 = out_dir / "fake_bank_year_part2.csv"
    _write_csv(path1, [t for t in txns if t.day <= PART1_END], malformed_lines=[])
    _write_csv(path2, [t for t in txns if t.day >= PART2_START], malformed_lines=[])
    return path1, path2


if __name__ == "__main__":
    out = Path(__file__).resolve().parents[3] / "samples" / "bank_year"
    for path in generate_year(out):
        print(f"wrote {path}")

"""Generates FAKE, messy-format bank CSV exports for samples/bank.

Deliberately realistic-messy: ';' delimiter, comma decimals, dd/mm/yyyy
dates, accented merchant names, and two files with overlapping date ranges
(as real "statement so far" exports from the same account often are),
plus a few malformed rows to exercise connector error handling.

Run with: python -m ayin.generators.fake_bank
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date
from pathlib import Path

SEED = 42
YEAR, MONTH = 2026, 1
HEADER = ["Date", "Référence", "Libellé", "Montant"]
DECIMAL_PLACES = 3  # TND

MERCHANTS = [
    "Café de la Place",
    "Épicerie El Fjer",
    "Carrefour Market",
    "Pharmacie Ibn Khaldoun",
    "Boulangerie Dar Ejja",
    "Restaurant Le Baroque",
    "Station Service Agil",
]

# Fixed (not random) rows so merchant-matching tests can rely on them:
# messy spellings of known merchants (case, accents, store numbers,
# punctuation), a specific-vs-general pair (Carrefour Express vs Carrefour),
# and two merchants that deliberately have no rule.
VARIANT_ROWS = [
    (2, "CAFE DE LA PLACE", -4_500),
    (3, "Cafe de la Place 12", -6_000),
    (4, "EPICERIE EL-FJER", -23_100),
    (6, "Épicerie El Fjer #03", -18_750),
    (7, "CARREFOUR MARKET 0231", -54_300),
    (8, "Carrefour Market #12", -31_200),
    (9, "Carrefour Express Lac", -12_900),
    (11, "CARREFOUR EXPRESS 07", -8_400),
    (12, "STATION AGIL 0042", -60_000),
    (13, "PHARMACIE IBN KHALDOUN 2", -15_600),
    (14, "Librairie Al Kitab", -35_000),
    (16, "LIBRAIRIE AL-KITAB 5", -22_000),
    (21, "Kiosque Lac 2", -2_500),
    (22, "KIOSQUE LAC 2", -3_000),
    (23, "Kiosque Lac 2", -2_000),
]


@dataclass
class Txn:
    day: date
    ref: str
    description: str
    amount_minor: int  # signed, minor units (millimes)


def _format_amount(amount_minor: int) -> str:
    sign = "-" if amount_minor < 0 else ""
    magnitude = abs(amount_minor)
    divisor = 10**DECIMAL_PLACES
    whole, frac = divmod(magnitude, divisor)
    return f"{sign}{whole},{str(frac).zfill(DECIMAL_PLACES)}"


def _generate_transactions() -> list[Txn]:
    rng = random.Random(SEED)
    txns: list[Txn] = []
    ref_counter = 1

    def next_ref() -> str:
        nonlocal ref_counter
        ref = f"REF{ref_counter:04d}"
        ref_counter += 1
        return ref

    txns.append(Txn(date(YEAR, MONTH, 1), next_ref(), "Salaire Société", 2_500_000))
    txns.append(Txn(date(YEAR, MONTH, 5), next_ref(), "Loyer Appartement", -800_000))

    for day_num in range(1, 32):
        day = date(YEAR, MONTH, day_num)
        for _ in range(rng.randint(1, 3)):
            merchant = rng.choice(MERCHANTS)
            amount_minor = -rng.randint(5_000, 150_000)
            txns.append(Txn(day, next_ref(), merchant, amount_minor))

    # Same-day, identical description+amount, but two distinct real
    # transactions (different references) -> must NOT be collapsed by dedup.
    twin_merchant, twin_amount = MERCHANTS[0], -12_500
    txns.append(Txn(date(YEAR, MONTH, 10), next_ref(), twin_merchant, twin_amount))
    txns.append(Txn(date(YEAR, MONTH, 10), next_ref(), twin_merchant, twin_amount))

    for day_num, description, amount_minor in VARIANT_ROWS:
        txns.append(Txn(date(YEAR, MONTH, day_num), next_ref(), description, amount_minor))

    return txns


def _write_csv(path: Path, txns: list[Txn], malformed_lines: list[str]) -> None:
    lines = [";".join(HEADER)]
    for txn in sorted(txns, key=lambda t: (t.day, t.ref)):
        lines.append(
            ";".join(
                [
                    txn.day.strftime("%d/%m/%Y"),
                    txn.ref,
                    txn.description,
                    _format_amount(txn.amount_minor),
                ]
            )
        )
    lines.extend(malformed_lines)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def generate(out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    txns = _generate_transactions()

    part1 = [t for t in txns if t.day.day <= 20]
    part2 = [t for t in txns if t.day.day >= 15]

    path1 = out_dir / "fake_bank_part1.csv"
    path2 = out_dir / "fake_bank_part2.csv"

    _write_csv(
        path1,
        part1,
        malformed_lines=["32/13/2026;REF9001;Date invalide;-10,000"],
    )
    _write_csv(
        path2,
        part2,
        malformed_lines=[
            "16/01/2026;REF9002;Montant non numérique;treize,cinq",
            "17/01/2026;REF9003;Colonne manquante",
        ],
    )
    return path1, path2


if __name__ == "__main__":
    out = Path(__file__).resolve().parents[3] / "samples" / "bank"
    p1, p2 = generate(out)
    print(f"wrote {p1}")
    print(f"wrote {p2}")

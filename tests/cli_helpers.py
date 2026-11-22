"""Shared by the CLI-level tests."""

import re
from pathlib import Path

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
JANUARY = [SAMPLES / "bank" / "fake_bank_part1.csv", SAMPLES / "bank" / "fake_bank_part2.csv"]
YEAR = [
    SAMPLES / "bank_year" / "fake_bank_year_part1.csv",
    SAMPLES / "bank_year" / "fake_bank_year_part2.csv",
]
PROFILE = ["--profile", "fake_bank_tn"]
STATEMENT_HEADER = "Date;Libellé;Montant;Référence\n"


def ok(result) -> str:
    """Stdout of an `ayin(...)` result that must have exited 0."""
    code, out, err = result
    assert code == 0, (out, err)
    return out


def ids(listing: str) -> dict[str, str]:
    """{insight type: short id} from `insights list` output (first of each type)."""
    found = {}
    for line in listing.splitlines():
        match = re.match(r"([0-9a-f]{8})\s+\w+\s+(\w+)\s", line)
        if match:
            found.setdefault(match.group(2), match.group(1))
    return found

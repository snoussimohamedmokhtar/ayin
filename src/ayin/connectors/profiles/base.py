"""Bank profile: describes how to parse one bank's CSV export format."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BankProfile:
    name: str
    delimiter: str
    date_format: str          # as understood by datetime.strptime
    decimal_separator: str    # e.g. ',' or '.'
    encoding: str
    currency: str
    decimal_places: int       # minor-unit exponent, e.g. 3 for TND, 2 for EUR
    tz_offset: str            # e.g. '+01:00'

    date_column: str
    description_column: str
    reference_column: str | None = None  # bank's own transaction id, if present

    # Amount is either one signed column, or separate debit/credit columns
    # (common for some bank exports). Exactly one of the two must be set.
    amount_column: str | None = None
    debit_column: str | None = None
    credit_column: str | None = None

    def __post_init__(self) -> None:
        has_amount = self.amount_column is not None
        has_debit_credit = self.debit_column is not None and self.credit_column is not None
        if has_amount == has_debit_credit:
            raise ValueError(
                "BankProfile needs either amount_column, or both debit_column "
                "and credit_column, but not both forms"
            )

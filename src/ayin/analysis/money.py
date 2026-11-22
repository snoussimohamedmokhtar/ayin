"""Formatting integer minor units for human-readable summaries."""

from __future__ import annotations

# ISO 4217 minor-unit exponents for currencies we expect to see.
CURRENCY_EXPONENTS = {"TND": 3, "EUR": 2, "USD": 2, "GBP": 2, "CHF": 2, "JPY": 0}


def format_minor(amount_minor: int, currency: str, *, plus: bool = False) -> str:
    exponent = CURRENCY_EXPONENTS.get(currency)
    if exponent is None:
        return f"{amount_minor} minor units {currency}"
    sign = "-" if amount_minor < 0 else ("+" if plus and amount_minor > 0 else "")
    whole, fraction = divmod(abs(amount_minor), 10**exponent)
    text = f"{whole:,}" + (f".{fraction:0{exponent}d}" if exponent else "")
    return f"{sign}{text} {currency}"

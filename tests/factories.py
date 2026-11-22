import itertools
from datetime import date

from ayin.analysis.data import UNCATEGORIZED, Txn

_ids = itertools.count(1)


def assert_money_is_int(numbers) -> None:
    """Every value under a key ending in '_minor' (at any depth) must be an int."""
    if isinstance(numbers, dict):
        for key, value in numbers.items():
            if key.endswith("_minor"):
                values = value.values() if isinstance(value, dict) else [value]
                assert all(type(v) is int for v in values), (key, value)
            else:
                assert_money_is_int(value)
    elif isinstance(numbers, list):
        for item in numbers:
            assert_money_is_int(item)


def txn(
    day: date | str,
    amount_minor: int,
    *,
    currency: str = "TND",
    entity: str | None = None,
    category: str = UNCATEGORIZED,
    text: str | None = None,
) -> Txn:
    n = next(_ids)
    return Txn(
        event_id=n,
        source="test",
        dedup_key=f"k{n}",
        day=date.fromisoformat(day) if isinstance(day, str) else day,
        amount_minor=amount_minor,
        currency=currency,
        text=text or entity or "x",
        entity=entity,
        category=category,
    )

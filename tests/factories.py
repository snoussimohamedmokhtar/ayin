import itertools
from datetime import date

from ayin.analysis.data import UNCATEGORIZED, Txn

_ids = itertools.count(1)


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

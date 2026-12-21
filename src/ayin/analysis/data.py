"""Loads transaction events, with their linked entity, for the analyzers."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from ayin.analysis.periods import Period, month_key
from ayin.merchants.rules import KINDS

TRANSFER_CATEGORY = "transfer"
INCOME_CATEGORY = "income"
UNCATEGORIZED = "uncategorized"


@dataclass(frozen=True)
class Txn:
    event_id: int
    source: str
    dedup_key: str
    day: date  # local date, from `ts` (never ts_utc)
    amount_minor: int
    currency: str
    text: str
    entity: str | None
    category: str
    account: str = ""  # label of the account the transaction belongs to

    @property
    def month(self) -> str:
        return month_key(self.day)

    @property
    def ref(self) -> str:
        """Identity that survives a database rebuild, unlike event_id."""
        return f"{self.source}:{self.dedup_key}"


def load_transactions(conn: sqlite3.Connection) -> list[Txn]:
    role_placeholders = ", ".join("?" * len(KINDS))
    rows = conn.execute(
        f"""
        SELECT e.id, e.source, e.dedup_key, e.ts, e.amount_minor, e.currency, e.text,
               en.canonical_name AS entity, en.category AS category, a.label AS account
        FROM events e
        JOIN accounts a ON a.id = e.account_id
        LEFT JOIN event_entities l ON l.rowid = (
            SELECT l2.rowid FROM event_entities l2
            WHERE l2.event_id = e.id AND l2.role IN ({role_placeholders})
            ORDER BY l2.role = 'merchant' DESC
            LIMIT 1
        )
        LEFT JOIN entities en ON en.id = l.entity_id
        WHERE e.type = 'transaction' AND e.amount_minor IS NOT NULL
        ORDER BY e.ts_utc, e.id
        """,
        KINDS,
    ).fetchall()
    return [
        Txn(
            event_id=row["id"],
            source=row["source"],
            dedup_key=row["dedup_key"],
            day=date.fromisoformat(row["ts"][:10]),
            amount_minor=row["amount_minor"],
            currency=row["currency"],
            text=row["text"] or "",
            entity=row["entity"],
            category=row["category"] or UNCATEGORIZED,
            account=row["account"],
        )
        for row in rows
    ]


def is_transfer(txn: Txn) -> bool:
    return txn.category == TRANSFER_CATEGORY


def is_income(txn: Txn) -> bool:
    """Income is the 'income' category plus uncategorized inflows; a positive
    amount in any other category is a refund and reduces that category's spending."""
    return txn.category == INCOME_CATEGORY or (
        txn.category == UNCATEGORIZED and txn.amount_minor > 0
    )


def data_coverage(txns: list[Txn]) -> Period:
    days = [txn.day for txn in txns]
    return Period(min(days), max(days))

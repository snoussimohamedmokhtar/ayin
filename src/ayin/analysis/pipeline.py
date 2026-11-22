"""Runs every analyzer over the same data, as of one date."""

from __future__ import annotations

from datetime import date

from ayin.analysis.anomalies import detect_anomalies
from ayin.analysis.cashflow import project_cashflow
from ayin.analysis.data import Txn
from ayin.analysis.findings import Finding
from ayin.analysis.recurring import detect_recurring
from ayin.analysis.summary import monthly_summary


def transactions_as_of(txns: list[Txn], as_of: date) -> list[Txn]:
    return [t for t in txns if t.day <= as_of]


def analyze(txns: list[Txn], *, as_of: date) -> list[Finding]:
    """All findings, in a fixed analyzer order. Data after `as_of` is ignored."""
    visible = transactions_as_of(txns, as_of)
    if not visible:
        return []
    return [
        *monthly_summary(visible),
        *detect_recurring(visible, as_of=as_of),
        *detect_anomalies(visible),
        *project_cashflow(visible, as_of=as_of),
    ]

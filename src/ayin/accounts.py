"""Accounts: one person, several accounts on a platform.

An account has a label chosen by the user (`google-main`, `tiktok-2`) and, where the source
has an identity, a keyed hash of it. The identity itself (user name, e-mail) is never stored
and labels are never printed next to an identity. Every error here is a count or a fixed
sentence, never a value from an export.

Nothing in this module commits: the caller's transaction decides.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

LABEL = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
OPTION = "--account"


class AccountError(Exception):
    """An account problem that can be shown to the user."""


@dataclass(frozen=True)
class Account:
    id: int
    platform: str
    label: str
    identity_hash: str | None
    created_at: str


def _from_row(row: sqlite3.Row) -> Account:
    return Account(
        row["id"], row["platform"], row["label"], row["identity_hash"], row["created_at"]
    )


def validate_label(label: str) -> str:
    if not LABEL.fullmatch(label):
        raise AccountError(
            "an account label is 1 to 32 characters: lowercase letters, digits and dashes, "
            "starting with a letter or digit"
        )
    return label


def default_label(platform: str) -> str:
    return f"{platform}-main"


def list_accounts(conn: sqlite3.Connection, platform: str | None = None) -> list[Account]:
    sql = "SELECT * FROM accounts"
    params: tuple = ()
    if platform is not None:
        sql += " WHERE platform = ?"
        params = (platform,)
    return [_from_row(r) for r in conn.execute(sql + " ORDER BY platform, id", params)]


def by_label(conn: sqlite3.Connection, label: str) -> Account | None:
    row = conn.execute("SELECT * FROM accounts WHERE label = ?", (label,)).fetchone()
    return _from_row(row) if row else None


def event_count(conn: sqlite3.Connection, account: Account) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM events WHERE account_id = ?", (account.id,)
    ).fetchone()[0]


def _create(conn: sqlite3.Connection, platform: str, label: str) -> Account:
    if by_label(conn, label) is not None:
        raise AccountError("that label already belongs to an account of another platform")
    conn.execute("INSERT INTO accounts (platform, label) VALUES (?, ?)", (platform, label))
    return by_label(conn, label)  # type: ignore[return-value]


def choose(conn: sqlite3.Connection, platform: str, label: str | None) -> Account:
    """The account an import goes to; creates it if the label is new (uncommitted).

    Without a label: the platform's only account, or `<platform>-main` if there is none yet.
    """
    if label is None:
        existing = list_accounts(conn, platform)
        if not existing:
            return _create(conn, platform, default_label(platform))
        if len(existing) == 1:
            return existing[0]
        labels = ", ".join(a.label for a in existing)
        raise AccountError(
            f"this platform has {len(existing)} accounts ({labels}): say which one with "
            f"{OPTION} LABEL"
        )
    validate_label(label)
    found = by_label(conn, label)
    if found is None:
        return _create(conn, platform, label)
    if found.platform != platform:
        raise AccountError("that label belongs to an account of another platform")
    return found


def account_id_for(conn: sqlite3.Connection, platform: str, label: str | None = None) -> int:
    """The id for sources without an identity (bank, Windows logs); creates it if needed."""
    return choose(conn, platform, label).id


@dataclass(frozen=True)
class IdentityDecision:
    fill: bool  # store the identity on the account
    check_overlap: bool  # the account has events and no identity yet: the caller must compare
    note: str | None = None


def judge_identity(
    conn: sqlite3.Connection, account: Account, identity_hash: str | None
) -> IdentityDecision:
    """Whether this export may go into `account`. Raises AccountError when it may not."""
    if identity_hash is None:
        if account.identity_hash is not None:
            raise AccountError(
                "the export has no account identity to compare with the one stored for this "
                "label; nothing was imported"
            )
        return IdentityDecision(False, False, "the export has no account identity to store")
    other = conn.execute(
        "SELECT label FROM accounts WHERE platform = ? AND identity_hash = ? AND id != ?",
        (account.platform, identity_hash, account.id),
    ).fetchone()
    if other is not None:
        raise AccountError(
            "this export belongs to an account that is stored under another label; "
            "nothing was imported"
        )
    if account.identity_hash is not None:
        if account.identity_hash != identity_hash:
            raise AccountError(
                "this export does not belong to the account with this label (the identity "
                "differs); nothing was imported"
            )
        return IdentityDecision(False, False)
    return IdentityDecision(True, event_count(conn, account) > 0)


def store_identity(conn: sqlite3.Connection, account: Account, identity_hash: str) -> None:
    conn.execute("UPDATE accounts SET identity_hash = ? WHERE id = ?", (identity_hash, account.id))


@dataclass(frozen=True)
class Summary:
    account: Account
    events: int
    first_day: str | None
    last_day: str | None
    own_messages: int  # direct messages with the person's own other accounts


def summaries(conn: sqlite3.Connection, platform: str | None = None) -> list[Summary]:
    """Per account: how many events, over which days, how many DMs with own accounts."""
    out = []
    for account in list_accounts(conn, platform):
        row = conn.execute(
            "SELECT COUNT(*), MIN(substr(ts, 1, 10)), MAX(substr(ts, 1, 10)) FROM events"
            " WHERE account_id = ?",
            (account.id,),
        ).fetchone()
        own = [
            a.identity_hash
            for a in list_accounts(conn, account.platform)
            if a.identity_hash and a.id != account.id
        ]
        own_messages = 0
        if own:
            own_messages = conn.execute(
                "SELECT COUNT(*) FROM events WHERE account_id = ? AND json_extract(metadata,"
                f" '$.partner') IN ({', '.join('?' * len(own))})",
                (account.id, *own),
            ).fetchone()[0]
        out.append(Summary(account, row[0], row[1], row[2], own_messages))
    return out


def render(items: list[Summary]) -> str:
    """A table of labels and counts. Identities are never shown, only whether one is stored."""
    if not items:
        return "No accounts yet. They are created by the first import."
    header = ["LABEL", "PLATFORM", "EVENTS", "FIRST DAY", "LAST DAY", "IDENTITY", "OWN-DMS"]
    rows = [
        [
            i.account.label,
            i.account.platform,
            f"{i.events:,}",
            i.first_day or "-",
            i.last_day or "-",
            "yes" if i.account.identity_hash else "no",
            f"{i.own_messages:,}" if i.own_messages else "-",
        ]
        for i in items
    ]
    widths = [max(len(r[c]) for r in [header, *rows]) for c in range(len(header))]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        for row in [header, *rows]
    )

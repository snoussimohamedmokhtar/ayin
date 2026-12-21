"""The identity of a Google account: its first e-mail address, as a keyed hash.

Only the Profile product's JSON is read for it (`emails[].value`). The address is normalised
(lower case, trimmed; for gmail.com and googlemail.com also without dots and "+tag"), hashed
under its own tag and never stored, printed or logged. The Account product (it holds IP
addresses) and every other product are never opened here.
"""

from __future__ import annotations

from dataclasses import dataclass

from ayin.google import export
from ayin.takeout import products
from ayin.takeout.archive import collect, members, open_archive, open_member
from ayin.takeout.jsonstream import iter_records

KIND = "account:google"
GMAIL = ("gmail.com", "googlemail.com")


def normalise_email(value: object) -> str | None:
    """The comparable form of an address, or None when it is not one."""
    if not isinstance(value, str):
        return None
    text = value.strip().casefold()
    if text.count("@") != 1:
        return None
    local, domain = text.split("@")
    domain = domain.strip()
    local = local.strip()
    if not local or not domain or " " in text:
        return None
    if domain in GMAIL:
        local = local.split("+", 1)[0].replace(".", "")
        domain = "gmail.com"
        if not local:
            return None
    return f"{local}@{domain}"


@dataclass(frozen=True)
class Found:
    profile_files: int  # Profile JSON files opened
    email: str | None  # normalised, only to be hashed at once


def _first_email(record: object, key: str | None) -> str | None:
    if isinstance(record, dict):
        if key == "emails":
            return normalise_email(record.get("value"))
        emails = record.get("emails")
        if isinstance(emails, list):
            for item in emails:
                found = normalise_email(item.get("value") if isinstance(item, dict) else None)
                if found:
                    return found
    return None


def find(paths, max_member_mb: float = export.DEFAULT_MAX_MEMBER_MB) -> Found:
    """The first e-mail of the Profile JSON of the given exports, if there is one."""
    exports, _ = collect(paths)
    max_bytes = int(max_member_mb * 1_000_000)
    opened = 0
    for one in exports:
        for part in (one.parts[n] for n in sorted(one.parts)):
            with open_archive(part) as archive:
                for member in members(archive):
                    if member.extension != "json" or member.encrypted or member.size > max_bytes:
                        continue
                    product, _ = products.item_of(products.top_level_parts(member.name))
                    if product != "Profile":
                        continue
                    opened += 1
                    try:
                        with open_member(archive, member) as raw:
                            for key, record in iter_records(raw):
                                email = _first_email(record, key)
                                if email:
                                    return Found(opened, email)
                    except export.READ_ERRORS:
                        continue
    return Found(opened, None)

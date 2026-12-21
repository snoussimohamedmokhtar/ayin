"""Finding: the common output of every analyzer."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass, replace

from ayin.analysis.periods import Period

# Bump when identity keys change meaning, so old fingerprints stop matching.
FINGERPRINT_VERSION = 1


@dataclass(frozen=True)
class Finding:
    type: str
    period: Period
    currency: str | None
    numbers: dict  # JSON-serializable; money keys end in '_minor' and hold ints
    summary: str
    evidence: tuple[int, ...]  # event ids, for display only (not stable across rebuilds)
    fingerprint: str
    assumptions: tuple[str, ...] = ()
    account: str | None = None  # label, for a per-account finding; None = all accounts


def fingerprint(finding_type: str, identity: dict) -> str:
    """Stable id for a finding: only `identity` counts, never numbers or evidence."""
    payload = json.dumps(
        {"v": FINGERPRINT_VERSION, "type": finding_type, "identity": identity},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def make_finding(
    finding_type: str,
    identity: dict,
    *,
    period: Period,
    currency: str | None,
    numbers: dict,
    summary: str,
    evidence: Iterable[int],
    assumptions: Iterable[str] = (),
) -> Finding:
    return Finding(
        type=finding_type,
        period=period,
        currency=currency,
        numbers=numbers,
        summary=summary,
        evidence=tuple(sorted(set(evidence))),
        fingerprint=fingerprint(finding_type, identity),
        assumptions=tuple(assumptions),
    )


def for_account(finding: Finding, label: str) -> Finding:
    """The same finding computed over one account's events only.

    Its fingerprint puts the label into the identity, so it never collides with the combined
    finding (whose fingerprint is unchanged) or with another account's.
    """
    return replace(
        finding,
        account=label,
        fingerprint=fingerprint(finding.type, {"account": label, "of": finding.fingerprint}),
    )

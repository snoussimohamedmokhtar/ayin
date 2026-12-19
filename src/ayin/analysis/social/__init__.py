"""Analyzers over imported social-media events (counts and times only, never content)."""

from __future__ import annotations

from datetime import date

from ayin.analysis.findings import Finding
from ayin.analysis.social.data import SocialEvent


def analyze_social(events: list[SocialEvent], *, as_of: date) -> list[Finding]:
    """All social findings in a fixed analyzer order. Each stream uses its own as-of date."""
    return []

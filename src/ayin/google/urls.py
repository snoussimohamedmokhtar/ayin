"""What is taken from the links in Google activity: a normalised link, a video id, a search term.

Nothing here is ever printed or stored as is: the callers hash the results.
"""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import parse_qs, urlsplit

from ayin.google.domains import clean_host

_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{6,20}")
_YOUTUBE = re.compile(r"(?:^|\.)(youtube\.com|youtube-nocookie\.com)$")
_PATH_ID = re.compile(r"/(?:shorts|embed|live|v)/([A-Za-z0-9_-]{6,20})")


def split(url: str):
    """The parsed link, or None when it is not an http(s) link with a usable host."""
    try:
        parts = urlsplit(url.strip())
        host = clean_host(parts.hostname or "")
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or host is None:
        return None
    return parts


def unwrap_redirect(url: str) -> str:
    """The target of a google.com/url?q=... redirect, else the link itself."""
    parts = split(url)
    if parts is not None and parts.hostname and parts.hostname.lower().endswith("google.com"):
        if parts.path == "/url":
            query = parse_qs(parts.query)
            for name in ("q", "url"):
                target = query.get(name, [""])[0]
                if split(target) is not None:
                    return target
    return url


def normalise_url(url: str) -> str | None:
    """scheme://host/path?query without the fragment, port 80/443 and letter case of the host."""
    parts = split(unwrap_redirect(url))
    if parts is None:
        return None
    host = clean_host(parts.hostname or "")
    port = parts.port
    shown = f":{port}" if port and port not in (80, 443) else ""
    path = parts.path or "/"
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme.lower()}://{host}{shown}{path}{query}"


def host_of(url: str) -> str | None:
    parts = split(unwrap_redirect(url))
    return clean_host(parts.hostname or "") if parts is not None else None


def video_id(url: str) -> str | None:
    """The video id of a youtube.com, music.youtube.com or youtu.be link."""
    parts = split(url)
    if parts is None:
        return None
    host = clean_host(parts.hostname or "") or ""
    found = None
    if host == "youtu.be" or host.endswith(".youtu.be"):
        found = parts.path.strip("/").split("/")[0]
    elif _YOUTUBE.search(host):
        found = parse_qs(parts.query).get("v", [""])[0]
        if not found:
            match = _PATH_ID.match(parts.path)
            found = match.group(1) if match else ""
    return found if found and _VIDEO_ID.fullmatch(found) else None


def normalise_text(text: str) -> str:
    """Case, width and spacing folded, so the same words in two readers hash alike."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def search_term(url: str | None, fallback: str) -> str:
    """The search term: the `q` (or `search_query`) value of the link, else `fallback`."""
    if url:
        parts = split(url)
        if parts is not None:
            query = parse_qs(parts.query)
            for name in ("q", "search_query"):
                value = query.get(name, [""])[0]
                if value.strip():
                    return normalise_text(value)
    return normalise_text(fallback)

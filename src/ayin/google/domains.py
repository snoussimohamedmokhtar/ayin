"""Registrable domains from the Public Suffix List, and the user's chrome_exclude.toml.

`public_suffix_list.dat` is a pinned, unmodified copy of https://publicsuffix.org/list/
(Mozilla Public License 2.0, https://mozilla.org/MPL/2.0/; the version is on its VERSION line).
It is updated by hand, never fetched by the program. Only its ICANN section is used: private
suffixes such as blogspot.com would make every hosted site look like its own domain, and
grouping them under the provider is the more private choice.
"""

from __future__ import annotations

import ipaddress
import re
import tomllib
from functools import lru_cache
from importlib import resources
from pathlib import Path

from ayin import config

EXCLUDE_FILE = "chrome_exclude.toml"
_HOST = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*")


class ExcludeError(Exception):
    """chrome_exclude.toml cannot be used; the message never quotes its content."""


@lru_cache(maxsize=1)
def _rules() -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    """(plain rules, wildcard parents, exceptions) of the ICANN section."""
    text = (
        resources.files("ayin.google")
        .joinpath("public_suffix_list.dat")
        .read_text(encoding="utf-8")
    )
    plain: set[str] = set()
    wild: set[str] = set()
    exceptions: set[str] = set()
    inside = False
    for line in text.splitlines():
        if line.startswith("// ===BEGIN ICANN DOMAINS==="):
            inside = True
        elif line.startswith("// ===END ICANN DOMAINS==="):
            break
        if not inside or not line.strip() or line.startswith("//"):
            continue
        rule = line.split()[0].lower()
        if rule.startswith("!"):
            exceptions.add(rule[1:])
        elif rule.startswith("*."):
            wild.add(rule[2:])
        else:
            plain.add(rule)
    return frozenset(plain), frozenset(wild), frozenset(exceptions)


def clean_host(host: str) -> str | None:
    """A lower-case ASCII host name, or None for an IP address or something unusable."""
    host = host.strip().strip(".").lower()
    if not host or len(host) > 253:
        return None
    try:
        ipaddress.ip_address(host.strip("[]"))
        return None
    except ValueError:
        pass
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    return host if _HOST.fullmatch(host) else None


def registrable_domain(host: str) -> str | None:
    """`www.example.co.uk` -> `example.co.uk`; None for IPs, bare suffixes and bad hosts."""
    host = clean_host(host)
    if host is None:
        return None
    plain, wild, exceptions = _rules()
    labels = host.split(".")
    suffix_len = 1  # an unknown final label counts as a suffix of its own
    for start in range(len(labels)):
        candidate = ".".join(labels[start:])
        length = len(labels) - start
        if candidate in exceptions:
            suffix_len = length - 1
            break
        parent = ".".join(labels[start + 1 :])
        if candidate in plain or (parent in wild and start + 1 < len(labels)):
            suffix_len = max(suffix_len, length)
            break
    if len(labels) <= suffix_len:
        return None
    return ".".join(labels[-(suffix_len + 1) :])


def load_excluded(path: Path | None = None) -> frozenset[str]:
    """Domains from chrome_exclude.toml (`domains = ["example.com", ...]`), if the file exists."""
    if path is None:
        base = config.data_dir()
        if base is None:
            return frozenset()
        path = base / EXCLUDE_FILE
    if not path.is_file():
        return frozenset()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise ExcludeError(f"{EXCLUDE_FILE} cannot be read as TOML") from None
    domains = data.get("domains", [])
    if not isinstance(domains, list) or not all(isinstance(d, str) for d in domains):
        raise ExcludeError(f'{EXCLUDE_FILE} must hold: domains = ["example.com", ...]')
    cleaned = set()
    for entry in domains:
        host = clean_host(entry.removeprefix("*."))
        if host is None:
            raise ExcludeError(f"{EXCLUDE_FILE} has an entry that is not a domain name")
        cleaned.add(registrable_domain(host) or host)
    return frozenset(cleaned)


def is_excluded(host: str, excluded: frozenset[str]) -> bool:
    """Whether the host's registrable domain (or the host itself) is on the list."""
    if not excluded:
        return False
    cleaned = clean_host(host)
    if cleaned is None:
        return False
    return (registrable_domain(cleaned) or cleaned) in excluded

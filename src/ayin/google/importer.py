"""The Google import: records in, events out, one transaction, nothing printed that is a value.

Per record: the product and verb decide the event type (`rules`); the target (search term,
link, video, app) is reduced to a keyed hash; the dedup key is
`google|type|UTC second|hashed target`, so JSON and HTML of the same account, overlapping
exports, and YouTube history against My Activity YouTube all collapse to one event. Between the
two formats of one account a record within 2 seconds of a stored one (same type and target) is
also taken as the same event, and counted apart.

Nothing stored or printed is a title, search term, link, channel, prompt or (unless the user
listed it) an app name: those are hashes. Gemini events carry no text at all.
"""

from __future__ import annotations

import bisect
import json
import os
import sqlite3
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from ayin import accounts
from ayin.google import PLATFORM, SOURCE, domains, export, identity, readers, rules, times, urls
from ayin.google.apps import AppRules
from ayin.social.mapping import parse_offset
from ayin.social.secret import Hasher, SecretError, open_hasher
from ayin.takeout import activity
from ayin.takeout.archive import TakeoutError

PARSER_VERSION = "google-1"
BATCH = 2000
FALLBACK_SECONDS = 2
PAIR_WINDOW_SECONDS = 26 * 3600  # a wrong zone shows up as a whole number of hours
OVERLAP_SHARE = 0.05
OVERLAP_MIN_KEYS = 50
CHROME_WINDOW_SECONDS = 120
META_PREFIX = "google_last_import:"
SKIP_OTHER = "other"
NO_TIME = rules.NO_TIME
NO_PROFILE_NOTE = "identity not checked (no Profile in this export)"
NO_EMAIL_NOTE = "identity not checked (no e-mail found in the Profile of this export)"


class GoogleImportError(Exception):
    """The import was refused or failed; the message is fixed text and counts, never values."""


@dataclass
class GoogleResult:
    dry_run: bool = False
    account: str | None = None
    read: export.ReadStats = field(default_factory=export.ReadStats)
    records: int = 0
    bad_records: int = 0
    stored: Counter = field(default_factory=Counter)  # event type -> new events
    duplicates: Counter = field(default_factory=Counter)  # same key already stored or seen
    fallback: Counter = field(default_factory=Counter)  # other format, within 2 seconds
    skipped: Counter = field(default_factory=Counter)  # (reason, product name) -> records
    kept: Counter = field(default_factory=Counter)  # product name -> records that became events
    formats: Counter = field(default_factory=Counter)  # "json"/"html" -> records read
    guessed: int = 0  # HTML times with no zone, read in the local offset
    no_seconds: int = 0  # HTML times without seconds
    pair_diffs: Counter = field(default_factory=Counter)  # seconds (HTML - JSON) -> pairs
    overlap_other: int = 0
    need_shared_keys: bool = False  # identity empty, account has events: the export must share keys
    shared_keys: int = 0  # export events already stored for this account (either format)
    stored_before: int = 0  # events the account held before this import
    keys_seen: int = 0
    included_records: int = 0  # activity records of the products that can become events
    unknown_verb: int = 0  # of those, records whose action wording is not recognised
    chrome_total: int = 0
    chrome_seen_in_activity: int = 0
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def median_difference(self) -> float | None:
        values = sorted(self.pair_diffs.elements())
        return statistics.median(values) if values else None

    def summary(self) -> dict:
        """The counts kept for `google stats`: no value of any kind."""
        return {
            "records": self.records,
            "bad_records": self.bad_records,
            "stored": dict(self.stored),
            "duplicates": dict(self.duplicates),
            "fallback": dict(self.fallback),
            "skipped": {f"{reason}|{name}": n for (reason, name), n in self.skipped.items()},
            "kept": dict(self.kept),
            "included_records": self.included_records,
            "unknown_verb": self.unknown_verb,
            "formats": dict(self.formats),
            "guessed": self.guessed,
            "no_seconds": self.no_seconds,
            "pairs": sum(self.pair_diffs.values()),
            "median_difference": self.median_difference(),
            "files": dict(self.read.files_read),
            "not_opened": self.read.files_not_opened,
        }


@dataclass(frozen=True)
class _Event:
    type: str
    utc: datetime
    precision: str
    key: str
    target: str  # hash, "" when there is none
    fmt: str
    metadata: dict
    origin: str
    digest: str
    line: int


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y%m%dT%H%M%S")


class _Builder:
    """Turns records into events or counted skips, with every hash taken here."""

    def __init__(
        self, hasher: Hasher, apps: AppRules, excluded: frozenset[str], result: GoogleResult
    ) -> None:
        self.hasher = hasher
        self.apps = apps
        self.excluded = excluded
        self.result = result

    def _skip(self, reason: str, name: str | None) -> None:
        self.result.skipped[(reason, name or SKIP_OTHER)] += 1

    def build(self, raw: readers.Raw) -> _Event | None:
        result = self.result
        if raw.problem:
            result.bad_records += 1
            return None
        result.formats[raw.fmt] += 1
        if raw.kind == readers.ACTIVITY and rules.is_included(raw.product):
            result.included_records += 1
            result.unknown_verb += raw.verb is None
        if raw.kind == readers.CHROME:
            decision = rules.Decision(rules.CHROME_VISIT, None, "Chrome")
        else:
            decision = rules.classify(raw.product, raw.verb, raw.from_ads)
        if decision.event_type is None:
            self._skip(decision.reason or rules.OTHER_VERB, decision.product)
            return None
        if raw.utc is None:
            reason = raw.how if raw.how in (times.AMBIGUOUS_ZONE, times.UNKNOWN_ORDER) else NO_TIME
            self._skip(reason, decision.product)
            return None
        event = self._event(decision.event_type, raw)
        if event is not None:
            self.result.kept[decision.product or SKIP_OTHER] += 1
        return event

    def _hash(self, kind: str, value: str) -> str:
        return self.hasher.digest(f"google:{kind}", value)

    def _event(self, event_type: str, raw: readers.Raw) -> _Event | None:
        meta: dict = {"product": raw.product or "Chrome", "format": raw.fmt}
        if raw.how == times.GUESSED:
            meta["time"] = "guessed"
        target = ""
        if event_type in (rules.SEARCH, rules.YOUTUBE_SEARCH):
            term = urls.search_term(raw.url, raw.title)
            if not term:
                return self._no_target(raw)
            target = self._hash("query", term)
        elif event_type in (rules.VISIT, rules.CHROME_VISIT):
            normal = urls.normalise_url(raw.url or "")
            host = urls.host_of(raw.url or "")
            if normal is None or host is None:
                return self._no_target(raw)
            if domains.is_excluded(host, self.excluded):
                self._skip(
                    rules.EXCLUDED_DOMAIN,
                    "Chrome" if event_type == rules.CHROME_VISIT else raw.product,
                )
                return None
            target = self._hash("url", normal)
            domain = domains.registrable_domain(host)
            if domain:
                meta["domain"] = domain
            if raw.title:
                meta["title"] = self._hash("title", urls.normalise_text(raw.title))
        elif event_type == rules.YOUTUBE_WATCH:
            video = urls.video_id(raw.url or "")
            if video is None:
                return self._no_target(raw)
            target = self._hash("video", video)
            if raw.title:
                meta["title"] = self._hash("title", urls.normalise_text(raw.title))
            if raw.channel:
                meta["channel"] = self._hash("channel", urls.normalise_text(raw.channel))
        elif event_type == rules.SITE_ACTIVITY:
            normal = urls.normalise_url(raw.url or "")
            if normal is not None:
                target = self._hash("url", normal)
            elif raw.title.strip():
                target = self._hash("title", urls.normalise_text(raw.title))
            else:
                return self._no_target(raw)
            meta["stream"] = "site_activity"  # no domain, no title: only the hashed target
        elif event_type == rules.APP_USE:
            name = raw.title.strip()
            if not name:
                return self._no_target(raw)
            target = self._hash("app", urls.normalise_text(name))
            meta["app_category"] = self.apps.category(name)
            if self.apps.is_clear(name):
                meta["app"] = name
        # ai_prompt: no target, no title, no text of any kind
        if raw.fmt == "html" and not raw.has_seconds:
            self.result.no_seconds += 1
        if raw.how == times.GUESSED:
            self.result.guessed += 1
        if event_type == rules.AI_PROMPT:
            key = f"{SOURCE}|{event_type}|{_stamp(raw.utc)}|{raw.verb}"
        else:
            key = f"{SOURCE}|{event_type}|{_stamp(raw.utc)}|{target}"
        meta["hashes"] = {"target": target} if target else {}
        return _Event(
            event_type,
            raw.utc,
            "day" if event_type in rules.DAY_ONLY else "second",
            key,
            target,
            raw.fmt,
            meta,
            raw.origin,
            raw.digest,
            raw.line,
        )

    def _no_target(self, raw: readers.Raw) -> None:
        self._skip(rules.NO_TARGET, raw.product)


def _batch_id(conn: sqlite3.Connection, origin: str, digest: str, cache: dict) -> int:
    if digest in cache:
        return cache[digest]
    profile = f"{SOURCE}:{PLATFORM}"
    row = conn.execute(
        "SELECT id FROM import_batches WHERE file_hash = ? AND profile = ?", (digest, profile)
    ).fetchone()
    if row:
        cache[digest] = row["id"]
    else:
        cache[digest] = conn.execute(
            "INSERT INTO import_batches (source, profile, parser_version, file_path, file_hash,"
            " row_count) VALUES (?, ?, ?, ?, ?, NULL)",
            (SOURCE, profile, PARSER_VERSION, origin or "export", digest or origin or "export"),
        ).lastrowid
    return cache[digest]


class _Existing:
    """What the account already holds: keys with their format, and targets by time."""

    def __init__(self, conn: sqlite3.Connection | None, account_id: int | None) -> None:
        self.formats: dict[str, str] = {}
        self.by_target: dict[tuple[str, str], list[tuple[float, str]]] = {}
        if conn is None or account_id is None:
            return
        rows = conn.execute(
            "SELECT dedup_key, type, ts_utc, json_extract(metadata, '$.format') AS fmt,"
            " json_extract(metadata, '$.hashes.target') AS target"
            " FROM events WHERE source = ? AND account_id = ?",
            (SOURCE, account_id),
        )
        for row in rows:
            self.formats[row["dedup_key"]] = row["fmt"] or ""
            self.add_target(row["type"], row["target"] or "", row["ts_utc"], row["fmt"] or "")

    def add_target(self, event_type: str, target: str, ts_utc: str, fmt: str) -> None:
        moment = datetime.strptime(ts_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        bisect.insort(
            self.by_target.setdefault((event_type, target), []), (moment.timestamp(), fmt)
        )

    def other_format_near(self, event: _Event) -> list[float]:
        """Seconds (event - stored) to stored events of the other format with the same target.

        An event with no target (a Gemini prompt) is paired only within the fallback window: any
        other pairing would be a guess.
        """
        found = []
        moment = event.utc.timestamp()
        window = PAIR_WINDOW_SECONDS if event.target else FALLBACK_SECONDS
        for when, fmt in self.by_target.get((event.type, event.target), ()):
            if fmt and fmt != event.fmt and abs(when - moment) <= window:
                found.append(moment - when)
        return found


def import_google(
    conn: sqlite3.Connection | None,
    paths: list[Path],
    policy: times.ZonePolicy,
    *,
    labels: dict[str, str] | None = None,
    **options,
) -> GoogleResult:
    """Import Takeout zips or folders into one Google account, atomically.

    `labels` is the user's own action wording (see `ayin.google.labels`). The other options
    are those of `_import_google`. Raises GoogleImportError and changes nothing when the import
    is refused.
    """
    try:
        with activity.extra_labels(labels):
            return _import_google(conn, paths, policy, **options)
    except TakeoutError as exc:  # a path that does not exist, or no Takeout in it
        raise GoogleImportError(str(exc)) from None


def _import_google(
    conn: sqlite3.Connection | None,
    paths: list[Path],
    policy: times.ZonePolicy,
    *,
    account: str | None = None,
    dry_run: bool = False,
    accept_overlap: bool = False,
    excluded_domains: frozenset[str] = frozenset(),
    apps: AppRules | None = None,
    max_member_mb: float = export.DEFAULT_MAX_MEMBER_MB,
    accept_unknown_verbs: bool = False,
    accept_new_identity: bool = False,
) -> GoogleResult:
    """Import Takeout zips or folders into one Google account, atomically.

    Raises GoogleImportError and changes nothing when the import is refused. With `dry_run`
    the database is not touched (`conn` may be None), the hash key is not created, and the
    counts are those a real import into an empty account would give.
    """
    result = GoogleResult(dry_run=dry_run)
    apps = apps or AppRules.from_config()
    profile = identity.find(paths, max_member_mb)
    if dry_run or conn is None:
        result.notes.append(
            "identity is compared in a real import (a Profile e-mail was found)"
            if profile.email
            else NO_PROFILE_NOTE
            if not profile.profile_files
            else NO_EMAIL_NOTE
        )
        hasher = Hasher(os.urandom(32))
        return _run(
            None,
            paths,
            policy,
            result,
            hasher,
            apps,
            excluded_domains,
            None,
            accept_overlap,
            max_member_mb,
            None,
            accept_unknown_verbs,
        )
    try:
        with conn:
            hasher = open_hasher(conn)
            chosen = accounts.choose(conn, PLATFORM, account)
            identity_hash = hasher.digest(identity.KIND, profile.email) if profile.email else None
            need_overlap = False
            if identity_hash is None:
                result.notes.append(NO_EMAIL_NOTE if profile.profile_files else NO_PROFILE_NOTE)
            else:
                decision = accounts.judge_identity(conn, chosen, identity_hash)
                need_overlap = decision.check_overlap and not accept_new_identity
                if decision.fill:
                    accounts.store_identity(conn, chosen, identity_hash)
                    result.notes.append("the account identity was stored for this label")
            result.account = chosen.label
            result.need_shared_keys = need_overlap
            return _run(
                conn,
                paths,
                policy,
                result,
                hasher,
                apps,
                excluded_domains,
                chosen.id,
                accept_overlap,
                max_member_mb,
                chosen.label,
                accept_unknown_verbs,
            )
    except SecretError as exc:
        raise GoogleImportError(str(exc)) from None
    except accounts.AccountError as exc:
        raise GoogleImportError(str(exc)) from None


def _run(
    conn: sqlite3.Connection | None,
    paths: list[Path],
    policy: times.ZonePolicy,
    result: GoogleResult,
    hasher: Hasher,
    apps: AppRules,
    excluded: frozenset[str],
    account_id: int | None,
    accept_overlap: bool,
    max_member_mb: float,
    label: str | None,
    accept_unknown_verbs: bool = False,
) -> GoogleResult:
    existing = _Existing(conn, account_id)
    result.stored_before = len(existing.formats)
    other_keys: set[str] = set()
    if conn is not None and account_id is not None:
        other_keys = {
            row[0]
            for row in conn.execute(
                "SELECT dedup_key FROM events WHERE source = ? AND account_id != ?",
                (SOURCE, account_id),
            )
        }
    builder = _Builder(hasher, apps, excluded, result)
    local_tz = parse_offset(_offset_text(policy.local_minutes))
    local_text = _offset_text(policy.local_minutes)
    seen_this_run: set[str] = set()
    pending: list[tuple] = []
    batches: dict[str, int] = {}

    def flush() -> None:
        if conn is None or not pending:
            return
        conn.executemany(
            """
            INSERT INTO events (ts, tz_offset, ts_utc, ts_precision, source, type, value, unit,
                                metadata, dedup_key, source_file, source_line, import_batch_id,
                                account_id)
            VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?)
            """,
            pending,
        )
        pending.clear()

    for raw in export.read_exports(paths, policy, result.read, max_member_mb):
        result.records += 1
        event = builder.build(raw)
        if event is None:
            continue
        if event.key in seen_this_run:
            result.duplicates[event.type] += 1
            continue
        if event.key in other_keys:
            result.overlap_other += 1
        seen_this_run.add(event.key)
        stored_format = existing.formats.get(event.key)
        if stored_format is not None:
            result.shared_keys += 1
            result.duplicates[event.type] += 1
            if stored_format and stored_format != event.fmt:
                result.pair_diffs[0] += 1
            continue
        near = existing.other_format_near(event)
        if near:
            closest = min(near, key=abs)
            result.pair_diffs[round(closest)] += 1
            if abs(closest) <= FALLBACK_SECONDS:
                result.shared_keys += 1
                result.fallback[event.type] += 1
                continue
        existing.formats[event.key] = event.fmt
        existing.add_target(
            event.type, event.target, event.utc.strftime("%Y-%m-%dT%H:%M:%SZ"), event.fmt
        )
        result.stored[event.type] += 1
        if conn is None:
            continue
        local = event.utc.astimezone(local_tz)
        pending.append(
            (
                local.replace(tzinfo=None).isoformat(timespec="seconds"),
                local_text,
                event.utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                event.precision,
                SOURCE,
                event.type,
                json.dumps(event.metadata, sort_keys=True),
                event.key,
                event.origin or "export",
                event.line,
                _batch_id(conn, event.origin, event.digest, batches),
                account_id,
            )
        )
        if len(pending) >= BATCH:
            flush()
    flush()

    result.keys_seen = len(seen_this_run)
    stats = result.read
    if stats.files_unreadable and not result.dry_run:
        raise GoogleImportError(
            f"{stats.files_unreadable:,} files could not be read; nothing was imported"
        )
    if (
        not accept_overlap
        and result.keys_seen >= OVERLAP_MIN_KEYS
        and result.overlap_other / result.keys_seen >= OVERLAP_SHARE
        and not result.dry_run
    ):
        raise GoogleImportError(
            f"{result.overlap_other:,} of the {result.keys_seen:,} events in this export already "
            "exist under another Google account, so it may be that account's export. "
            "Nothing was imported. If it really is this account, run again with --accept-overlap"
        )
    if result.need_shared_keys and result.stored_before and not result.shared_keys:
        raise GoogleImportError(
            f"none of the {result.keys_seen:,} events in this export match the "
            f"{result.stored_before:,} events already stored for this label, which has no "
            "account identity yet, so it may be another account's export. Nothing was "
            "imported. If it really is this account, run again with --accept-new-identity"
        )
    _check_verbs(result, accept_unknown_verbs)
    if conn is not None and account_id is not None and label is not None:
        total, matched = chrome_overlap(conn, account_id)
        result.chrome_total, result.chrome_seen_in_activity = total, matched
        conn.execute(
            "INSERT OR REPLACE INTO app_meta (name, value) VALUES (?, ?)",
            (META_PREFIX + label, json.dumps(result.summary(), sort_keys=True)),
        )
    _add_notes(result)
    return result


UNKNOWN_VERB_SHARE = 0.20


def _check_verbs(result: GoogleResult, accepted: bool) -> None:
    """Refuse (or, in a dry run, warn) when too many records have unrecognised wording."""
    total, unknown = result.included_records, result.unknown_verb
    if not total or unknown / total <= UNKNOWN_VERB_SHARE:
        return
    share = f"{unknown:,} of {total:,} activity records ({100 * unknown / total:.0f}%)"
    if result.dry_run:
        result.warnings.append(
            f"{share} have an action wording that is not recognised; a real import would "
            "refuse. See `ayin takeout inspect --show-verbs`, then google_labels.toml"
        )
    elif not accepted:
        raise GoogleImportError(
            f"{share} have an action wording that is not recognised, so most of them would be "
            "left out. Nothing was imported. Run `ayin takeout inspect --show-verbs` and add "
            "the phrases to google_labels.toml, or run again with --accept-unknown-verbs"
        )
    else:
        result.warnings.append(f"{share} have an unrecognised action wording (accepted)")


def _offset_text(minutes: int) -> str:
    sign = "+" if minutes >= 0 else "-"
    hours, rest = divmod(abs(minutes), 60)
    return f"{sign}{hours:02d}:{rest:02d}"


def _add_notes(result: GoogleResult) -> None:
    if result.guessed:
        result.notes.append(
            f"{result.guessed:,} HTML times have no zone and were read in the local offset "
            "(a guess)"
        )
    if result.no_seconds:
        result.warnings.append(
            f"{result.no_seconds:,} HTML times have no seconds: they cannot match the same "
            "events in a JSON export exactly"
        )
    median = result.median_difference()
    if median is not None:
        pairs = sum(result.pair_diffs.values())
        near = sum(n for d, n in result.pair_diffs.items() if abs(d) <= FALLBACK_SECONDS)
        result.notes.append(
            f"HTML against JSON: {pairs:,} matched pairs, median difference {median:g} s, "
            f"{near:,} within {FALLBACK_SECONDS} s"
        )
        if abs(median) > FALLBACK_SECONDS:
            result.warnings.append(
                "the two formats differ by more than a few seconds: the HTML zone is probably "
                "wrong (set [takeout.zones] or local_offset in settings.toml)"
            )


def chrome_overlap(conn: sqlite3.Connection, account_id: int) -> tuple[int, int]:
    """(Chrome visits, those whose link was also "Visited" in My Activity within 2 minutes)."""
    visits: dict[str, list[float]] = {}
    for row in conn.execute(
        "SELECT ts_utc, json_extract(metadata, '$.hashes.target') AS target FROM events"
        " WHERE source = ? AND account_id = ? AND type = 'visit'",
        (SOURCE, account_id),
    ):
        when = datetime.strptime(row["ts_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        visits.setdefault(row["target"], []).append(when.timestamp())
    for times_ in visits.values():
        times_.sort()
    total = matched = 0
    for row in conn.execute(
        "SELECT ts_utc, json_extract(metadata, '$.hashes.target') AS target FROM events"
        " WHERE source = ? AND account_id = ? AND type = 'chrome_visit'",
        (SOURCE, account_id),
    ):
        total += 1
        when = datetime.strptime(row["ts_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        seen = visits.get(row["target"], [])
        index = bisect.bisect_left(seen, when.timestamp() - CHROME_WINDOW_SECONDS)
        if index < len(seen) and seen[index] <= when.timestamp() + CHROME_WINDOW_SECONDS:
            matched += 1
    return total, matched

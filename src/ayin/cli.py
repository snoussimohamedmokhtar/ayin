"""The `ayin` command line. Everything is local; the only input location is AYIN_DATA_DIR."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path

from ayin import accounts, config
from ayin.analysis.checkin.features import daily_features, has_view_day
from ayin.analysis.data import UNCATEGORIZED, load_transactions
from ayin.analysis.pipeline import (
    analyze,
    checkins_as_of,
    coverage,
    social_events_as_of,
    system_events_as_of,
    transactions_as_of,
)
from ayin.analysis.social.data import load_social_events
from ayin.analysis.system.data import load_system_events
from ayin.checkins import (
    HIGH,
    LOW,
    CheckinError,
    count_checkins,
    effective_date,
    load_checkins,
    save_checkin,
)
from ayin.connectors.csv_bank import BANK_PLATFORM, import_csv
from ayin.connectors.profiles import ProfileError, available_profiles
from ayin.connectors.winlog_json import PLATFORM as WINLOG_PLATFORM
from ayin.connectors.winlog_json import SOURCE as WINLOG_SOURCE
from ayin.connectors.winlog_json import WinlogFileError, import_winlog
from ayin.connectors.winlog_link import apply_winlog_mapping
from ayin.connectors.winlog_mapping import OTHER, MappingError, WinlogMapping
from ayin.db import get_connection, init_schema
from ayin.google import domains as google_domains
from ayin.google import importer as google_importer
from ayin.google import labels as google_labels
from ayin.google import report as google_report
from ayin.google import times as google_times
from ayin.google.apps import AppsError
from ayin.google.export import DEFAULT_MAX_MEMBER_MB as GOOGLE_MAX_MEMBER_MB
from ayin.insights.store import (
    STATUSES,
    InsightError,
    export_reviews,
    import_reviews,
    list_insights,
    save_run,
    set_status,
)
from ayin.inspector import DEFAULT_MAX_ENTRIES, DEFAULT_MAX_MB, InspectError, inspect_file
from ayin.merchants.linker import link_entities, list_unmatched
from ayin.merchants.rules import RuleMatcher, RulesError
from ayin.migrations import SCHEMA_VERSION, MigrationError
from ayin.report import ReportError, render_report
from ayin.social import stats as social_stats
from ayin.social.connector import SocialImportError, import_social, summarize_errors
from ayin.social.mapping import (
    SocialMappingError,
    load_mapping,
    local_offset_text,
    settings_username,
)
from ayin.takeout.archive import TakeoutError
from ayin.takeout.inspect import (
    DEFAULT_MAX_MEMBER_MB,
    DEFAULT_MAX_RECORDS,
    inspect_takeout,
)

MAX_ERROR_LINES = 20
EXIT_FAILURE = 1
EXIT_USAGE = 2
INSIGHT_TYPES = (
    "monthly_summary",
    "recurring",
    "price_change",
    "missed_recurring",
    "anomaly",
    "cashflow_projection",
    "system_usage",
    "usage_gap",
    "late_night",
    "unexpected_shutdowns",
    "shutdown_cluster",
    "recurring_crash",
    "rhythm_drift",
    "social_daily_volume",
    "social_quiet_week",
    "social_late_night",
    "social_rhythm_drift",
    "social_rewatch",
    "social_sessions",
    "social_long_session",
    "social_checking_frequency",
    "social_dm_rhythm",
    "social_network_growth",
    "checkin_association",
    "checkin_summary",
    "insufficient_data",
)
DEFAULT_STATUSES = ("new", "accepted")  # dismissed insights are hidden unless asked for


class CliError(Exception):
    def __init__(self, message: str, code: int = EXIT_FAILURE) -> None:
        super().__init__(message)
        self.code = code


def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


def _open_database() -> sqlite3.Connection:
    try:
        directory = config.checked_data_dir()
    except config.ConfigError as exc:
        raise CliError(str(exc), EXIT_USAGE) from None
    conn = get_connection(str(directory / config.DATABASE_FILE))
    try:
        backup = init_schema(conn)
    except MigrationError as exc:
        conn.close()
        raise CliError(f"Database upgrade failed: {exc}") from None
    if backup is not None:
        print(
            f"Database upgraded to schema version {SCHEMA_VERSION} (accounts). "
            f"A backup was saved as {backup.name}.",
            file=sys.stderr,
        )
    return conn


def _account_for(conn: sqlite3.Connection, platform: str, label: str | None) -> int:
    """The account id for an import of sources without an identity (bank, Windows logs)."""
    try:
        account_id = accounts.account_id_for(conn, platform, label)
    except accounts.AccountError as exc:
        raise CliError(str(exc), EXIT_USAGE) from None
    conn.commit()
    return account_id


# --- commands ---------------------------------------------------------------


def cmd_import(args: argparse.Namespace) -> int:
    try:
        profiles = available_profiles()
    except ProfileError as exc:
        raise CliError(str(exc)) from None
    profile = profiles.get(args.profile)
    if profile is None:
        names = ", ".join(sorted(profiles)) or "none"
        raise CliError(f"Unknown profile {args.profile!r}. Available: {names}", EXIT_USAGE)

    conn = _open_database()
    failed = False
    account_id = None
    for path in args.files:
        if not path.is_file():
            print(f"{path}: file not found", file=sys.stderr)
            failed = True
            continue
        if account_id is None:
            account_id = _account_for(conn, BANK_PLATFORM, args.account)
        try:
            result = import_csv(conn, path, profile, source=args.source, account_id=account_id)
        except (OSError, UnicodeDecodeError) as exc:
            if isinstance(exc, UnicodeDecodeError):
                reason = f"cannot be decoded as {profile.encoding}: wrong profile?"
            else:
                reason = f"cannot be read ({type(exc).__name__})"
            print(f"{path}: {reason}", file=sys.stderr)
            failed = True
            continue
        print(
            f"{path.name}: {result.inserted} imported, {result.duplicates} duplicates, "
            f"{len(result.errors)} errors"
        )
        # Line number and fixed reason only: the row itself is never printed.
        for error in result.errors[:MAX_ERROR_LINES]:
            print(f"  line {error.line}: {error.message}")
        if len(result.errors) > MAX_ERROR_LINES:
            print(f"  ... and {len(result.errors) - MAX_ERROR_LINES} more")
        if result.errors and not (result.inserted or result.duplicates):
            print(f"  no row could be read: is {profile.name!r} the right profile?")
    return EXIT_FAILURE if failed else 0


def cmd_link(args: argparse.Namespace) -> int:
    conn = _open_database()
    try:
        result = link_entities(conn, [RuleMatcher.from_config()])
    except RulesError as exc:
        raise CliError(f"Merchant rules: {exc}") from None
    print(
        f"{result.linked} linked, {result.unmatched} unmatched, {result.skipped} kept "
        f"(manual links), {len(result.conflicts)} conflicts"
    )
    for conflict in result.conflicts:
        names = " vs ".join(f"{c.name} ({c.kind})" for c in conflict.candidates)
        print(f"  conflict on {conflict.text!r}: {names}")
    if result.conflicts:
        print("Conflicting events are left unlinked. Make one rule more specific.")
    if result.unmatched:
        print("See the unmatched descriptions with `ayin unmatched`.")
    try:
        winlog = apply_winlog_mapping(conn)
    except MappingError as exc:
        raise CliError(f"Windows event mapping: {exc}") from None
    if winlog.events:
        print(
            f"Windows events: {winlog.events} checked, {winlog.retyped} retyped, "
            f"{winlog.apps_linked} linked to applications"
        )
    return 0


def cmd_unmatched(args: argparse.Namespace) -> int:
    groups = list_unmatched(_open_database(), limit=args.limit)
    if not groups:
        print("Every transaction is linked to a merchant.")
        return 0
    for group in groups:
        examples = " | ".join(group.examples)
        print(f"{group.count:>5}  {group.normalized_text}   e.g. {examples}")
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    conn = _open_database()
    txns = load_transactions(conn)
    system_events = load_system_events(conn)
    social_events = load_social_events(conn)
    checkins = load_checkins(conn)
    if not txns and not system_events and not social_events:
        raise CliError(
            "No data yet. Run `ayin import`, `ayin winlog import` or `ayin social import` first."
        )
    # Default: the last day of data, not today. An export ends on its export
    # date; counting days after it would invent missed payments or gaps.
    as_of = args.as_of or max(item.day for item in [*txns, *system_events, *social_events])
    visible = transactions_as_of(txns, as_of)
    visible_events = system_events_as_of(system_events, as_of)
    visible_social = social_events_as_of(social_events, as_of)
    visible_checkins = checkins_as_of(checkins, as_of)
    if not visible and not visible_events and not visible_social:
        raise CliError(f"No data on or before {as_of.isoformat()}.")

    findings = analyze(
        visible,
        as_of=as_of,
        system_events=visible_events,
        social_events=visible_social,
        checkins=visible_checkins,
    )
    result = save_run(
        conn,
        findings,
        visible,
        as_of=as_of,
        now=_now(),
        system_events=visible_events,
        social_events=visible_social,
        checkins=visible_checkins,
    )
    days = [item.day for item in [*visible, *visible_events, *visible_social]]
    print(
        f"Analysed {min(days).isoformat()}..{max(days).isoformat()} as of {as_of.isoformat()}: "
        f"{len(findings)} findings ({result.new} new, {result.updated} updated, "
        f"{result.unchanged} unchanged)."
    )
    sources = coverage(visible, visible_events, visible_social, visible_checkins, as_of=as_of)
    if len(sources) > 1 or any(src.as_of != as_of for src in sources):
        for src in sources:
            print(
                f"  {src.name}: {src.data_start.isoformat()}..{src.data_end.isoformat()}, "
                f"{src.count} events, analysed as of {src.as_of.isoformat()}"
            )
    if result.stale:
        print(f"{result.stale} earlier insights were not produced this time (hidden; use --all).")
    unlinked = sum(1 for t in visible if t.category == UNCATEGORIZED)
    if unlinked:
        print(f"{unlinked} transactions have no merchant: run `ayin link`, then `ayin unmatched`.")
    return 0


PAIRED_DAYS_NEEDED = 42  # the first result is possible after 6 complete weeks


def _ask_score(label: str) -> int:
    """Prompt for a 1-5 answer. The answer is never repeated back, even when it is wrong."""
    for _ in range(3):
        try:
            answer = input(f"{label} ({LOW}-{HIGH}): ").strip()
        except EOFError:
            break
        if answer.isdigit() and LOW <= int(answer) <= HIGH:
            return int(answer)
        print(f"Please answer with a whole number from {LOW} to {HIGH}.", file=sys.stderr)
    raise CliError("No valid answer was given; nothing was saved.", EXIT_USAGE)


def _paired_days_text(paired: int) -> str:
    """Progress towards the first possible result; the target is dropped once reached."""
    if paired < PAIRED_DAYS_NEEDED:
        return f"{paired} paired days ({PAIRED_DAYS_NEEDED} needed)"
    return f"{paired} paired days"


def cmd_checkin(args: argparse.Namespace) -> int:
    conn = _open_database()
    now = _now()
    today = effective_date(now)
    day = args.date or today
    if day > today:
        raise CliError("A check-in cannot be dated in the future.", EXIT_USAGE)
    mood, energy = args.mood, args.energy
    if mood is None or energy is None:
        print(f"Check-in for {day.isoformat()} (use --date to choose another day).")
        if mood is None:
            mood = _ask_score("Mood: 1 very low .. 5 very good")
        if energy is None:
            energy = _ask_score("Energy: 1 very low .. 5 very high")
    try:
        save_checkin(conn, day, mood, energy, now=now)
    except CheckinError as exc:
        raise CliError(str(exc), EXIT_USAGE) from None
    features = daily_features([e for e in load_social_events(conn) if not e.own_dm])
    paired = sum(1 for c in load_checkins(conn) if has_view_day(features, c.day))
    print(
        f"Saved check-in for {day.isoformat()}: {count_checkins(conn)} check-ins, "
        f"{_paired_days_text(paired)}"
    )
    return 0


def cmd_winlog_import(args: argparse.Namespace) -> int:
    try:
        mapping = WinlogMapping.from_config()
    except MappingError as exc:
        raise CliError(f"Windows event mapping: {exc}") from None
    conn = _open_database()
    failed = False
    account_id = None
    for path in args.files:
        if not path.is_file():
            print(f"{path}: file not found", file=sys.stderr)
            failed = True
            continue
        if account_id is None:
            account_id = _account_for(conn, WINLOG_PLATFORM, args.account)
        try:
            result = import_winlog(conn, path, mapping, account_id=account_id)
        except WinlogFileError as exc:
            print(f"{path}: {exc}", file=sys.stderr)
            failed = True
            continue
        except OSError as exc:
            print(f"{path}: cannot be read ({type(exc).__name__})", file=sys.stderr)
            failed = True
            continue
        print(
            f"{path.name}: {result.inserted} imported, {result.duplicates} duplicates, "
            f"{len(result.errors)} errors"
        )
        # Line number, field and reason only: record contents are never printed.
        for error in result.errors[:MAX_ERROR_LINES]:
            print(f"  line {error.line}: {error.message}")
        if len(result.errors) > MAX_ERROR_LINES:
            print(f"  ... and {len(result.errors) - MAX_ERROR_LINES} more")
    linked = apply_winlog_mapping(conn, mapping)
    if linked.apps_linked:
        print(f"{linked.apps_linked} crash and hang events linked to applications.")
    return EXIT_FAILURE if failed else 0


def cmd_winlog_stats(args: argparse.Namespace) -> int:
    conn = _open_database()
    rows = conn.execute(
        "SELECT type, ts, tz_offset, ts_utc, metadata FROM events WHERE source = ?"
        " ORDER BY ts_utc, dedup_key",
        (WINLOG_SOURCE,),
    ).fetchall()
    if not rows:
        print(
            "No Windows events yet. Export them with scripts/export_winlog.ps1, "
            "then run `ayin winlog import FILE`."
        )
        return 0
    per_log: dict[str, list[sqlite3.Row]] = {}
    types: Counter = Counter()
    unmapped: Counter = Counter()
    for row in rows:
        meta = json.loads(row["metadata"])
        per_log.setdefault(meta["log"], []).append(row)
        types[row["type"]] += 1
        if row["type"] == OTHER:
            unmapped[(meta["log"], meta["provider"], meta["event_id"])] += 1

    print(f"{len(rows)} Windows events")
    for log, items in sorted(per_log.items()):
        first, last = items[0], items[-1]
        print(
            f"  {log}: {len(items)} events, {first['ts']}{first['tz_offset']} .. "
            f"{last['ts']}{last['tz_offset']}"
        )
    print("By type:")
    for name, count in sorted(types.items(), key=lambda item: (-item[1], item[0])):
        print(f"  {count:>6}  {name}")
    _print_accounts(conn, WINLOG_PLATFORM)
    if unmapped:
        print(f"Most common unmapped events (log / provider / id), top {args.limit}:")
        ranked = sorted(unmapped.items(), key=lambda item: (-item[1], item[0]))
        for (log, provider, event_id), count in ranked[: args.limit]:
            print(f"  {count:>6}  {log} / {provider} / {event_id}")
        print("Map one by adding an [[event]] entry to winlog_events.toml in AYIN_DATA_DIR.")
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    try:
        report = inspect_file(
            args.file,
            hide_keys=args.hide_keys,
            max_mb=args.max_size_mb,
            max_entries=args.max_entries,
        )
    except InspectError as exc:
        raise CliError(str(exc)) from None
    print(report)
    return 0


def _takeout_local_offset(given: str | None) -> str | None:
    """The offset for local hours: the option, else settings.toml if it is there, else none."""
    if given is not None:
        return given
    try:
        return local_offset_text()
    except SocialMappingError:
        return None


def cmd_takeout_inspect(args: argparse.Namespace) -> int:
    try:
        report = inspect_takeout(
            args.paths,
            show_keys=args.show_keys,
            max_records=args.max_records,
            max_member_mb=args.max_member_mb,
            local_offset=_takeout_local_offset(args.local_offset),
            show_products=args.show_products,
            show_verbs=args.show_verbs,
            labels=google_labels.load(),
        )
    except google_labels.LabelsError as exc:
        raise CliError(str(exc), EXIT_USAGE) from None
    except TakeoutError as exc:
        raise CliError(str(exc)) from None
    print(report)
    return 0


def cmd_google_import(args: argparse.Namespace) -> int:
    try:
        offset = local_offset_text()
    except SocialMappingError as exc:
        if not args.dry_run:
            raise CliError(str(exc), EXIT_USAGE) from None
        offset = "+00:00"  # a dry run says so and goes on
        print(f"note: {exc}", file=sys.stderr)
    try:
        policy = google_times.ZonePolicy(
            _offset_minutes(offset), google_times.load_overrides()
        )
        excluded = google_domains.load_excluded()
        wording = google_labels.load()
    except (
        google_times.ZoneSettingsError,
        google_domains.ExcludeError,
        google_labels.LabelsError,
    ) as exc:
        raise CliError(str(exc), EXIT_USAGE) from None
    conn = None if args.dry_run else _open_database()
    try:
        result = google_importer.import_google(
            conn,
            args.paths,
            policy,
            account=args.account,
            dry_run=args.dry_run,
            accept_overlap=args.accept_overlap,
            excluded_domains=excluded,
            max_member_mb=args.max_member_mb,
            labels=wording,
            accept_unknown_verbs=args.accept_unknown_verbs,
            accept_new_identity=args.accept_new_identity,
        )
    except (google_importer.GoogleImportError, AppsError) as exc:
        raise CliError(str(exc)) from None
    finally:
        if conn is not None:
            conn.close()
    print("\n".join(google_report.render_result(result, offset)))
    return 0


def _offset_minutes(text: str) -> int:
    sign = -1 if text.startswith("-") else 1
    hours, minutes = text.lstrip("+-").split(":")
    return sign * (int(hours) * 60 + int(minutes))


def cmd_google_stats(args: argparse.Namespace) -> int:
    conn = _open_database()
    try:
        print("\n".join(google_report.render_stats(google_report.collect(conn))).lstrip("\n"))
    finally:
        conn.close()
    return 0


def cmd_social_import(args: argparse.Namespace) -> int:
    try:
        mapping = load_mapping(args.platform)
    except SocialMappingError as exc:
        raise CliError(str(exc), EXIT_USAGE) from None
    extra_problems: list[str] = []
    try:
        offset = local_offset_text()
    except SocialMappingError as exc:
        if not args.dry_run:
            raise CliError(str(exc), EXIT_USAGE) from None
        offset = "+00:00"  # a dry run reports this as one more problem and goes on
        extra_problems.append(str(exc))
    # A dry run never opens the database: nothing is created, written or keyed.
    conn = None if args.dry_run else _open_database()
    try:
        result = import_social(
            conn,
            args.file,
            mapping,
            offset,
            args.max_size_mb,
            args.max_entries,
            settings_username(),
            dry_run=args.dry_run,
            account=args.account,
            accept_new_identity=args.accept_new_identity,
        )
    except SocialImportError as exc:
        raise CliError(str(exc)) from None
    finally:
        if conn is not None:
            conn.close()
    result.problems[:0] = extra_problems
    label = "Dry run, nothing was written: " if args.dry_run else ""
    print(f"{label}{mapping.platform} export (times shown as local {offset}):")
    for stream in result.streams:
        if args.dry_run:
            print(f"  {stream.name}: {stream.found:,} found, {len(stream.errors):,} errors")
        else:
            print(
                f"  {stream.name}: {stream.found:,} found, {stream.inserted:,} imported, "
                f"{stream.updated:,} updated, {stream.unchanged:,} unchanged, "
                f"{len(stream.errors):,} errors"
            )
    # Grouped by stream and reason, with counts and the first record numbers. Record contents
    # are never printed, and no group can hide another.
    for stream in result.streams:
        if stream.empty:
            fields = ", ".join(f"{name} {n:,}" for name, n in sorted(stream.empty.items()))
            print(f"  stream '{stream.name}': kept, field empty: {fields}")
    groups = summarize_errors(result)
    if groups:
        print(f"  errors ({sum(g.count for g in groups):,} records dropped):")
    for group in groups:
        first = ", ".join(f"#{n:,}" for n in group.first)
        print(
            f"    stream '{group.stream}', {group.message} "
            f"({group.count:,} records, first {first})"
        )
    if result.account:
        print(f"  account: {result.account}")
    if result.own_account_messages:
        print(
            f"  {result.own_account_messages:,} direct messages are with your own accounts "
            "(left out of the combined analysis)"
        )
    for note in result.notes:
        print(f"  {note}")
    for warning in result.warnings:
        print(f"  warning: {warning}")
    if args.dry_run:
        if result.summaries:
            print(social_stats.render(result.summaries, [s.name for s in mapping.streams]))
        if result.problems:
            print(f"{len(result.problems):,} problem(s); a real import would be refused:")
            for problem in result.problems:
                print(f"  - {problem}")
        else:
            print("No problems found; a real import would go ahead.")
        return EXIT_FAILURE if result.problems else 0
    return 0


def cmd_social_stats(args: argparse.Namespace) -> int:
    conn = _open_database()
    if args.gaps:
        try:
            gaps = social_stats.collect_gaps(conn, args.stream, args.platform)
            print(social_stats.render_gaps(gaps))
        finally:
            conn.close()
        return 0
    try:
        stats = social_stats.collect(conn, args.platform)
        try:
            order = [s.name for s in load_mapping(args.platform or "tiktok").streams]
        except SocialMappingError:
            order = None
        print(social_stats.render(stats, order))
        _print_accounts(conn, args.platform or "tiktok")
    finally:
        conn.close()
    return 0


def cmd_accounts(args: argparse.Namespace) -> int:
    conn = _open_database()
    try:
        print(accounts.render(accounts.summaries(conn)))
    finally:
        conn.close()
    return 0


def _print_accounts(conn: sqlite3.Connection, platform: str | None) -> None:
    """Per-account counts, by label, when a platform has several accounts."""
    items = accounts.summaries(conn, platform)
    if len(items) >= 2:
        print()
        print("BY ACCOUNT")
        print(accounts.render(items))


def cmd_report(args: argparse.Namespace) -> int:
    try:
        text = render_report(_open_database(), args.month, by_account=args.by_account)
    except ReportError as exc:
        raise CliError(str(exc)) from None
    sys.stdout.write(text)
    return 0


def cmd_insights_list(args: argparse.Namespace) -> int:
    statuses = (args.status,) if args.status else DEFAULT_STATUSES
    insights = list_insights(
        _open_database(),
        statuses=statuses,
        types=args.type or None,
        include_stale=args.all,
        view="all",
    )
    if not insights:
        print("No insights. Run `ayin analyze` to create them.")
        return 0
    for insight in insights:
        stale = "" if insight.current else " (older run)"
        scope = f" [{insight.account}]" if insight.account else ""
        print(
            f"{insight.short_id}  {insight.status:<9}  {insight.type:<19}  "
            f"{insight.summary}{scope}{stale}"
        )
        if insight.note:
            print(f"{'':<12}note: {insight.note}")
    return 0


def _make_status_command(status: str) -> Callable[[argparse.Namespace], int]:
    def command(args: argparse.Namespace) -> int:
        try:
            insight = set_status(_open_database(), args.id, status, args.note, now=_now())
        except InsightError as exc:
            raise CliError(str(exc)) from None
        print(f"{insight.short_id} is now {insight.status}: {insight.summary}")
        return 0

    return command


def cmd_insights_export(args: argparse.Namespace) -> int:
    path: Path = args.file
    # Notes and check-ins are the user's own: never write them into the repo.
    if config.is_inside_repo(path):
        raise CliError(f"Refusing to write inside the source repo: {path}", EXIT_USAGE)
    if path.exists() and not args.force:
        raise CliError(f"{path} already exists (use --force to overwrite).")
    data = export_reviews(_open_database())
    try:
        path.write_text(
            json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        raise CliError(f"Cannot write {path}: {type(exc).__name__}") from None
    extra = f" and {len(data['checkins'])} check-ins" if data["checkins"] else ""
    print(f"Exported {len(data['insights'])} reviewed insights{extra} to {path}")
    return 0


def cmd_insights_import(args: argparse.Namespace) -> int:
    try:
        data = json.loads(args.file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError(f"Cannot read {args.file}: {type(exc).__name__}") from None
    except json.JSONDecodeError as exc:
        raise CliError(f"{args.file} is not valid JSON (line {exc.lineno}).") from None
    try:
        result = import_reviews(_open_database(), data, now=_now())
    except InsightError as exc:
        raise CliError(f"{args.file}: {exc}") from None
    print(
        f"{result.applied} updated, {result.unchanged} unchanged, "
        f"{result.unknown} not in this database."
    )
    if result.has_checkins:
        print(
            f"Check-ins: {result.checkins_applied} added or updated, "
            f"{result.checkins_unchanged} unchanged."
        )
    if result.unknown:
        print("Run `ayin analyze` first so those insights exist, then import again.")
    return 0


# --- argument parsing -------------------------------------------------------


def _iso_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {text!r}") from None


def _score(text: str) -> int:
    """A 1-5 option value. The message never quotes what was typed."""
    if text.isdigit() and LOW <= int(text) <= HIGH:
        return int(text)
    raise argparse.ArgumentTypeError(f"must be a whole number from {LOW} to {HIGH}")


def _checkin_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a date as YYYY-MM-DD") from None


def _add_account_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--account",
        default=None,
        metavar="LABEL",
        help="account label (created on first use; optional when the platform has one account)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ayin",
        description="Local-first personal data intelligence. "
        f"Reads and writes only inside {config.DATA_DIR_ENV}.",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p = sub.add_parser("import", help="import bank CSV files")
    p.add_argument("files", nargs="+", type=Path, metavar="FILE")
    p.add_argument("--profile", required=True, help="bank profile name")
    p.add_argument("--source", default="bank_csv", help="source label (default: bank_csv)")
    _add_account_option(p)
    p.set_defaults(func=cmd_import)

    p = sub.add_parser(
        "inspect",
        help="print only the structure of a JSON/JSONL/ZIP export (never any values)",
        description="Print key paths, value types, counts and shape hints for a JSON, JSON Lines "
        "or ZIP file. Never prints values. Keys are shown only when they look like field names; "
        "use --hide-keys if a key might hold a name. Needs no data folder and writes nothing.",
    )
    p.add_argument("file", type=Path, metavar="FILE")
    p.add_argument("--hide-keys", action="store_true", help="replace every key by <key N>")
    p.add_argument(
        "--max-size-mb",
        type=float,
        default=DEFAULT_MAX_MB,
        metavar="MB",
        help=f"refuse bigger files, or ZIPs that expand beyond this (default {DEFAULT_MAX_MB:g})",
    )
    p.add_argument(
        "--max-entries",
        type=int,
        default=DEFAULT_MAX_ENTRIES,
        metavar="N",
        help=f"refuse ZIPs with more entries (default {DEFAULT_MAX_ENTRIES})",
    )
    p.set_defaults(func=cmd_inspect)

    winlog = sub.add_parser("winlog", help="Windows event logs (from scripts/export_winlog.ps1)")
    wsub = winlog.add_subparsers(dest="winlog_command", required=True, metavar="ACTION")
    p = wsub.add_parser("import", help="import export files (JSON Lines)")
    p.add_argument("files", nargs="+", type=Path, metavar="FILE")
    _add_account_option(p)
    p.set_defaults(func=cmd_winlog_import)
    p = wsub.add_parser("stats", help="counts per log and type, date range, unmapped events")
    p.add_argument("--limit", type=int, default=15, metavar="N")
    p.set_defaults(func=cmd_winlog_stats)

    takeout = sub.add_parser("takeout", help="Google Takeout archives")
    tsub = takeout.add_subparsers(dest="takeout_command", required=True, metavar="ACTION")
    p = tsub.add_parser(
        "inspect",
        help="structure of Takeout zips: products, file counts, field types (never values)",
    )
    p.add_argument("paths", nargs="+", type=Path, metavar="FOLDER_OR_ZIP")
    p.add_argument(
        "--show-keys",
        action="store_true",
        help="also print field names that are not on the known list (they may hold names)",
    )
    p.add_argument("--max-records", type=int, default=DEFAULT_MAX_RECORDS)
    p.add_argument("--max-member-mb", type=float, default=DEFAULT_MAX_MEMBER_MB)
    p.add_argument(
        "--show-products",
        action="store_true",
        help="also print product names from caption cells that are not on the known list, "
        "with counts (for your own terminal; the output is not for pasting)",
    )
    p.add_argument(
        "--show-verbs",
        action="store_true",
        help="also print the leading words of action labels that are not recognised, when "
        "seen 20 times or more (for your own terminal; NOT FOR PASTING)",
    )
    p.add_argument(
        "--local-offset",
        metavar="+HH:MM",
        help="hours of the day in this local offset (default: settings.toml, else as written)",
    )
    p.set_defaults(func=cmd_takeout_inspect)

    google = sub.add_parser("google", help="Google Takeout activity (My Activity, YouTube, Chrome)")
    gsub = google.add_subparsers(dest="google_command", required=True, metavar="ACTION")
    p = gsub.add_parser("import", help="import Takeout zips or folders into a Google account")
    p.add_argument("paths", nargs="+", type=Path, metavar="FOLDER_OR_ZIP")
    p.add_argument("--account", metavar="LABEL", help="account label, e.g. google-main")
    p.add_argument("--dry-run", action="store_true", help="count what would be imported")
    p.add_argument(
        "--accept-overlap",
        action="store_true",
        help="import even if 5%% or more of the events already exist under another account",
    )
    p.add_argument(
        "--accept-unknown-verbs",
        action="store_true",
        help="import even if more than 20%% of the records have an unrecognised action wording",
    )
    p.add_argument(
        "--accept-new-identity",
        action="store_true",
        help="store this export's identity for an account that has events but no identity yet, "
        "even if the export shares no events with them",
    )
    p.add_argument("--max-member-mb", type=float, default=GOOGLE_MAX_MEMBER_MB)
    p.set_defaults(func=cmd_google_import)
    p = gsub.add_parser("stats", help="counts, days and hours of the imported Google events")
    p.set_defaults(func=cmd_google_stats)

    social = sub.add_parser("social", help="social-media exports (TikTok)")
    ssub = social.add_subparsers(dest="social_command", required=True, metavar="ACTION")
    p = ssub.add_parser("import", help="import an export (.json, or a .zip holding one)")
    p.add_argument("file", type=Path, metavar="FILE")
    p.add_argument("--platform", default="tiktok", help="mapping to use (default: tiktok)")
    p.add_argument("--max-size-mb", type=float, default=DEFAULT_MAX_MB, metavar="MB")
    p.add_argument("--max-entries", type=int, default=DEFAULT_MAX_ENTRIES, metavar="N")
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="check everything and list all problems; write nothing, create no key",
    )
    _add_account_option(p)
    p.add_argument(
        "--accept-new-identity",
        action="store_true",
        help="store this export's identity for an account that has events but no identity yet, "
        "even if the export shares no records with them",
    )
    p.set_defaults(func=cmd_social_import)
    p = ssub.add_parser("stats", help="per stream: counts, span, active days, hours (no values)")
    p.add_argument("--platform", default=None)
    p.add_argument(
        "--gaps",
        action="store_true",
        help="instead: gaps between consecutive records and session sizes (numbers only)",
    )
    p.add_argument("--stream", default="views", help="stream for --gaps (default: views)")
    p.set_defaults(func=cmd_social_stats)

    p = sub.add_parser(
        "checkin",
        help="record today's mood and energy (1-5); asks for what you do not pass",
    )
    p.add_argument("--mood", type=_score, default=None, metavar="1-5")
    p.add_argument("--energy", type=_score, default=None, metavar="1-5")
    p.add_argument(
        "--date",
        type=_checkin_date,
        default=None,
        metavar="YYYY-MM-DD",
        help="for a missed day (default: today; before 05:00 still counts for yesterday)",
    )
    p.set_defaults(func=cmd_checkin)

    p = sub.add_parser("accounts", help="list accounts: labels, platforms, counts (no identities)")
    p.set_defaults(func=cmd_accounts)

    p = sub.add_parser("link", help="link transactions to merchants using the rules")
    p.set_defaults(func=cmd_link)

    p = sub.add_parser("unmatched", help="list descriptions no rule matched, most frequent first")
    p.add_argument("--limit", type=int, default=None, metavar="N")
    p.set_defaults(func=cmd_unmatched)

    p = sub.add_parser("analyze", help="run the analyses and store the results as insights")
    p.add_argument(
        "--as-of",
        type=_iso_date,
        default=None,
        metavar="YYYY-MM-DD",
        help="default: the date of the last transaction",
    )
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("report", help="print the monthly report")
    p.add_argument("--month", default=None, metavar="YYYY-MM", help="default: the as-of month")
    p.add_argument(
        "--by-account",
        action="store_true",
        help="also one block per account (platforms with two or more accounts)",
    )
    p.set_defaults(func=cmd_report)

    insights = sub.add_parser("insights", help="review stored insights")
    isub = insights.add_subparsers(dest="insights_command", required=True, metavar="ACTION")

    p = isub.add_parser("list", help="list insights from the latest analysis")
    p.add_argument("--status", choices=STATUSES, help="only this status (default: new, accepted)")
    p.add_argument("--type", action="append", choices=INSIGHT_TYPES, help="only this type")
    p.add_argument("--all", action="store_true", help="include insights from older runs")
    p.set_defaults(func=cmd_insights_list)

    p = isub.add_parser("export", help="save statuses and notes to a JSON file (outside the repo)")
    p.add_argument("file", type=Path, metavar="FILE")
    p.add_argument("--force", action="store_true", help="overwrite FILE if it exists")
    p.set_defaults(func=cmd_insights_export)

    p = isub.add_parser("import", help="restore statuses and notes from an export (file wins)")
    p.add_argument("file", type=Path, metavar="FILE")
    p.set_defaults(func=cmd_insights_import)

    for status, verb in (("accepted", "accept"), ("dismissed", "dismiss")):
        p = isub.add_parser(verb, help=f"mark an insight as {status}")
        p.add_argument("id", help="insight id (at least 6 characters of its fingerprint)")
        p.add_argument("--note", default=None)
        p.set_defaults(func=_make_status_command(status))

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # Names like "Société" must not crash a legacy Windows console or a redirect.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except AttributeError:
            pass
    parser = build_parser()
    try:
        args, extra = parser.parse_known_args(argv)
        if extra:
            # A check-in is private: never repeat stray words back.
            shown = "(not shown)" if args.command == "checkin" else ": " + " ".join(extra)
            parser.error(f"unrecognized arguments {shown}".replace(" :", ":"))
    except SystemExit as exc:  # argparse already printed its message
        return exc.code if isinstance(exc.code, int) else EXIT_USAGE
    try:
        return args.func(args)
    except CliError as exc:
        print(f"ayin: {exc}", file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    sys.exit(main())

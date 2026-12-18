"""The `ayin` command line. Everything is local; the only input location is AYIN_DATA_DIR."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path

from ayin import config
from ayin.analysis.data import UNCATEGORIZED, load_transactions
from ayin.analysis.pipeline import analyze, transactions_as_of
from ayin.connectors.csv_bank import import_csv
from ayin.connectors.profiles import ProfileError, available_profiles
from ayin.connectors.winlog_link import apply_winlog_mapping
from ayin.connectors.winlog_mapping import MappingError
from ayin.db import get_connection, init_schema
from ayin.insights.store import (
    STATUSES,
    InsightError,
    export_reviews,
    import_reviews,
    list_insights,
    save_run,
    set_status,
)
from ayin.merchants.linker import link_entities, list_unmatched
from ayin.merchants.rules import RuleMatcher, RulesError
from ayin.report import ReportError, render_report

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
    init_schema(conn)
    return conn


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
    for path in args.files:
        if not path.is_file():
            print(f"{path}: file not found", file=sys.stderr)
            failed = True
            continue
        try:
            result = import_csv(conn, path, profile, source=args.source)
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
    if not txns:
        raise CliError("No transactions yet. Run `ayin import` first.")
    # Default: the last transaction, not today. A bank export ends on its export
    # date; counting days after it would invent missed payments.
    as_of = args.as_of or max(t.day for t in txns)
    visible = transactions_as_of(txns, as_of)
    if not visible:
        raise CliError(f"No transactions on or before {as_of.isoformat()}.")

    findings = analyze(txns, as_of=as_of)
    result = save_run(conn, findings, visible, as_of=as_of, now=_now())
    first, last = min(t.day for t in visible), max(t.day for t in visible)
    print(
        f"Analysed {first.isoformat()}..{last.isoformat()} as of {as_of.isoformat()}: "
        f"{len(findings)} findings ({result.new} new, {result.updated} updated, "
        f"{result.unchanged} unchanged)."
    )
    if result.stale:
        print(f"{result.stale} earlier insights were not produced this time (hidden; use --all).")
    unlinked = sum(1 for t in visible if t.category == UNCATEGORIZED)
    if unlinked:
        print(f"{unlinked} transactions have no merchant: run `ayin link`, then `ayin unmatched`.")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    try:
        text = render_report(_open_database(), args.month)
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
    )
    if not insights:
        print("No insights. Run `ayin analyze` to create them.")
        return 0
    for insight in insights:
        stale = "" if insight.current else " (older run)"
        print(
            f"{insight.short_id}  {insight.status:<9}  {insight.type:<19}  "
            f"{insight.summary}{stale}"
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
    # Notes are the user's own words about their finances: never write them into the repo.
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
    print(f"Exported {len(data['insights'])} reviewed insights to {path}")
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
    if result.unknown:
        print("Run `ayin analyze` first so those insights exist, then import again.")
    return 0


# --- argument parsing -------------------------------------------------------


def _iso_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {text!r}") from None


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
    p.set_defaults(func=cmd_import)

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
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse already printed its message
        return exc.code if isinstance(exc.code, int) else EXIT_USAGE
    try:
        return args.func(args)
    except CliError as exc:
        print(f"ayin: {exc}", file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    sys.exit(main())

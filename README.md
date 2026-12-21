# Ayin: Local-First Personal Data Intelligence

> **Ayin** comes from the Phoenician/Punic word *ʿyn*, "eye" (cf. Arabic عين).
> A system that lets an individual see their own data clearly, on their own machine.

| | |
|---|---|
| **Author** | Mohamed Mokhtar Snoussi |
| **Version** | 0.2 (core pipeline + Windows system logs) |
| **Language** | Python 3.11+ |
| **Storage** | SQLite |
| **Last updated** | December 2026 |

---

## 1. Overview

Ayin is a command-line tool that ingests a person's own data, models it as a
unified timeline of typed events, resolves the entities inside it (merchants,
counterparties, accounts), detects patterns with deterministic analytics, and
stores the results as reviewable **insights**. A local language model is
planned as the final layer, to explain findings in plain language.

Everything runs on the user's machine. No data leaves it.

### Motivation

Large platforms (social networks, ad tech) build detailed models of individuals
from their data, for their own benefit. Enterprise platforms such as Palantir
Foundry apply a three-step idea to organizations: **integrate** scattered data,
**model** it as real-world objects and relationships (an *ontology*), then let
people and AI **act** on it. Ayin applies the same pattern at the scale of one
person, with the data staying under that person's control.

Ayin is not a clone of any commercial product. It borrows the architectural
idea and implements it locally with a small, auditable code base.

---

## 2. Project Status

| Area | Status |
|---|---|
| Unified event store (SQLite) | Implemented |
| Bank CSV connector with per-bank profiles | Implemented |
| Entity resolution (merchants, counterparties) | Implemented |
| Analysis layer (summary, recurring, anomalies, cash-flow) | Implemented |
| Insight storage with accept/dismiss workflow | Implemented |
| CLI and deterministic text report | Implemented |
| Local LLM explanation layer | Designed, not started |
| Windows system-log connector and analyzers (sessions, late nights, shutdowns, crashes, rhythm) | Implemented |
| Export structure inspector (`ayin inspect`) | Implemented |
| Social-export connector (TikTok), import and stats | Implemented |
| Social analyzers, check-ins, correlation findings | Designed, not started |
| Additional connectors (Git, e-mail, other chats) | Planned |
| CI pipeline and containerization | Planned |

Current quality gate: **213 automated tests passing, linter clean.**

---

## 3. Design Principles

1. **Local-first and private by construction.** No network calls in application
   code. The test suite disables sockets, so any attempt to reach the network
   fails the build.
2. **Code computes, the model explains.** All arithmetic and statistics are done
   by deterministic code. A language model never produces a number; it only
   narrates findings that code already produced.
3. **Determinism.** The same input always yields the same output. Functions that
   depend on "now" take an explicit `as_of` date instead of reading the clock.
4. **Idempotence.** Re-running any step (import, link, analyze) never creates
   duplicates and never destroys user decisions.
5. **Provenance.** Every event records the file, line and import batch it came
   from, so results can be traced back to source data.
6. **Exact money.** Amounts are stored as integers in minor units (the Tunisian
   dinar has three decimals), never as floating-point numbers.
7. **Never guess silently.** Unrecognized merchants and ambiguous matches are
   reported to the user instead of being labeled automatically.

---

## 4. Architecture

```
 SOURCES            INGEST             MODEL                 ANALYZE             REVIEW
 -------            ------             -----                 -------             ------
 bank CSV   --->   per-bank     --->  events          --->   pure functions --->  insights
 Windows log       profile /          (timeline)             over Txn list        (new / accepted /
  (JSON Lines)     winlog parser           |                 - monthly summary     dismissed)
                                           v                 - recurring items         |
                                       entities +            - anomalies               v
                                       links                 - cash-flow          text report
                                       (rules, manual,       Finding objects      + CLI
                                        later LLM)           with evidence
```

The data flows in one direction. Each stage is a separate module and can be
tested in isolation.

### Repository layout

```
src/ayin/
  config.py              single accessor for AYIN_DATA_DIR (privacy audit point)
  db.py, schema.sql      connection and schema
  connectors/            CSV bank connector, bank profiles (repo + user TOML),
                         Windows log connector, event-id mapping (TOML)
  merchants/             normalizer, rules engine, entity linker
  analysis/              findings, money helpers, statistics, bank analyzers, pipeline
  analysis/system/       Windows log analyzers (sessions, late nights, shutdowns, ...)
  insights/              persistence and review workflow
  report.py              deterministic text report
  cli.py, __main__.py    command-line interface
  generators/            synthetic data generators
scripts/                 export_winlog.ps1 (run by the user; never by Ayin)
samples/                 synthetic data only (never real data): bank, bank_year, winlog
tests/                   unit and end-to-end tests
```

---

## 5. Data Model

| Table | Purpose |
|---|---|
| `accounts` | One row per account of a person on a platform: label chosen by the user, platform, keyed hash of the identity found in the export (never the identity itself). |
| `events` | Unified timeline. Every record from every source, in one shape. |
| `import_batches` | One row per imported file (hash, profile, parser version). |
| `entities` | Things in the user's world: merchants, counterparties, accounts. |
| `event_entities` | Links events to entities, with method (`rule`, `manual`, `llm`) and reason. |
| `analysis_runs` | One row per analysis run. |
| `analysis_run_sources` | Per run and source: data range, event count, and the as-of date actually used. |
| `insights` | Saved findings, keyed by fingerprint, with status and user note. |
| `insight_evidence` | Which transactions support each insight. |

Notable columns in `events`:

- `ts` (local wall-clock time), `tz_offset`, `ts_utc` (used for sorting),
  and `ts_precision` (`day` or `second`), because bank exports carry dates only.
- `amount_minor` (integer) with `currency`, enforced by a `CHECK` constraint.
- `value` / `unit` for non-monetary numbers (durations, counts).
- Windows log events use `source='winlog'`, `ts_precision='second'` and a type from
  the event-id mapping (`boot`, `shutdown`, `app_crash`, ..., or `other`).
- `dedup_key`, `source_file`, `source_line`, `import_batch_id` for provenance.
- `account_id`: the account the event belongs to. Dedup is unique per (source, account, dedup_key).

The database carries a schema version (`PRAGMA user_version`, currently 1). Opening an older
database migrates it once (see 6.11).

---

## 6. Components

### 6.1 Ingestion

Bank formats differ, so the connector is driven by a **profile**: a declarative
description of delimiter, encoding, date format, decimal separator and column
layout (either one signed amount column or separate debit/credit columns).
Profiles ship in the repository or are loaded from TOML files in the user's
private data directory. Invalid profiles fail at load with an error naming the
file and field, without echoing values.

Handling of real-world problems:

- **Overlapping statements.** Deduplication is content-based (bank reference when
  available, otherwise date, description, amount, currency and an occurrence
  index), never based on file name or hash. Overlapping exports do not
  double-count.
- **Identical same-day transactions.** The occurrence index keeps two identical
  purchases as two events.
- **Malformed rows.** They are skipped and reported by line number and a fixed
  reason, without printing the row content. The rest of the file still imports.
- **Re-importing the same file** is a no-op.

### 6.2 Entity Resolution

Raw descriptions such as `CARREFOUR MARKET 0231` and `Carrefour Market #12`
resolve to one merchant.

1. **Normalization:** Unicode decomposition to drop accents, uppercase, digits
   and punctuation removed, whitespace collapsed. Letters from non-Latin
   scripts are preserved.
2. **Rules:** TOML rules with whole-word keywords and optional regular
   expressions. Rules carry a category and a `kind` (`merchant` or
   `counterparty`, e.g. employer, landlord).
3. **Precedence:** user rules override repository rules; within a level the
   longest matching keyword wins; a tie between different merchants is recorded
   as a conflict and nothing is linked.
4. **Linking:** idempotent. Rule-made links are recomputed on every run and stale
   ones removed. Manual links are never modified.
5. **Unmatched report:** unrecognized descriptions are grouped by normalized
   text and ranked by frequency, giving the user a worklist for new rules.
6. **Extension point:** a `Matcher` protocol allows an LLM-based matcher to be
   appended after the rules. Its links are stored with `method='llm'`.

### 6.3 Analysis Layer

All analyzers are pure functions over a list of `Txn` records. Money is integer
arithmetic, each currency is analyzed separately, months are bucketed by local
date, transfers are excluded from income and spending, and incomplete months at
the data edges are flagged and excluded from baselines.

| Analyzer | Output |
|---|---|
| `monthly_summary` | Income, spending by category, net result, per month and currency. |
| `detect_recurring` | Recurring series with cadence (weekly/monthly), fixed or variable amount; `price_change` and `missed_recurring` findings for fixed series. |
| `detect_anomalies` | Unusually large spending using the median and the median absolute deviation (MAD). Falls back to a ratio rule when MAD is zero. |
| `project_cashflow` | Three-month net cash-flow projection as a low / expected / high range, with explicit assumptions. |

Each result is a `Finding`: type, period, numbers, a human-readable summary
rendered by code, supporting evidence, and a **fingerprint**. The fingerprint is
a versioned hash of what the finding *is* (for example entity, currency and
cadence), not of its numbers, so a finding is recognized across re-runs even as
data grows.

### 6.4 Insight Lifecycle

`analyze` saves findings as insights keyed by fingerprint. Re-running refreshes
numbers and `last_seen` but never changes the user's `status` or `note`, so a
dismissed insight stays dismissed. Evidence is stored as `(source, account, dedup_key)`
pairs rather than auto-incremented event IDs, so insights survive a rebuild of
the event table. A test imports files in reverse order into a fresh database and
verifies identical fingerprints and a byte-identical report. A failed run saves
nothing (single transaction).

Review decisions can be exported to and imported from a JSON file.

Findings from all sources go through the same lifecycle, including the system-log
findings described in 6.6.

### 6.5 Reporting and CLI

The report is plain text produced by code alone. It contains the monthly
summary, recurring items, price changes, missed payments, anomalies and the
projection with its assumptions. When Windows log events exist, a **SYSTEM
ACTIVITY** section follows (see 6.6), and a `Sources:` line lists each source's
data range and the as-of date it was analyzed with. Each line ends with a short
insight ID that can be passed to `accept` or `dismiss`.

| Command | Purpose |
|---|---|
| `import FILE... --profile NAME [--account LABEL]` | Import statements. |
| `link` | Match transactions to entities; show conflicts. Also re-applies the Windows event mapping and links crashing applications. |
| `unmatched` | List unrecognized descriptions. |
| `winlog import FILE... [--account LABEL]` | Import Windows log exports (JSON Lines). |
| `winlog stats [--limit N]` | Events per log with earliest and latest time, counts per type, most common unmapped events. |
| `inspect FILE [--hide-keys]` | Structure of a JSON/JSONL/ZIP export: paths, types, counts, shape hints. Never prints values. |
| `social import FILE [--platform NAME] [--account LABEL] [--accept-new-identity]` | Import a social-media export (.json or .zip) with keyed hashes; reports time-zone calibration. |
| `social stats` | Per stream: records, span, active days, hour histogram, sent/received. No values. |
| `takeout inspect PATH... [--show-keys] [--max-records N] [--max-member-mb MB]` | Structure of Google Takeout zips (folder or files, multi-part): products, file counts by type, JSON/CSV structure, which items are HTML-only. No data folder needed; writes nothing; never prints values or file names. |
| `google import PATH... [--account LABEL] [--dry-run] [--accept-overlap]` | Import Takeout zips or folders (My Activity, YouTube history, Chrome history; JSON or HTML) into a Google account. Atomic, idempotent, counts only. |
| `google stats` | Per account and event type: events, span, active days, hours (not for day-level streams), the last import's counts. No values. |
| `checkin [--mood 1-5] [--energy 1-5] [--date DATE]` | Record a daily check-in (asks for what is missing); prints only progress. |
| `analyze [--as-of DATE]` | Run all analyzers (bank, system, social, check-ins) and save insights. |
| `accounts` | List accounts: label, platform, event count, days, whether an identity is stored, DMs with your own accounts. |
| `report [--month YYYY-MM] [--by-account]` | Print the monthly report (all accounts together; `--by-account` adds one block per account). |
| `insights list / accept / dismiss` | Review insights (git-style ID prefixes). |
| `insights export / import FILE` | Back up review decisions and check-ins (never inside the repo). |

`--as-of` defaults to the latest day of data in any source, not today's date, so
an export that ends before the day it was made does not generate false "missed
payment" or "no use" alerts. Each source is analyzed up to the earlier of
`--as-of` and its own last day, so adding one source never changes another
source's results.

### 6.6 System Logs (Windows Event Log)

A second data source next to the bank CSV. It shows when the computer was on, how
that changes over weeks, and which programs keep crashing. "On" means the
computer was running, not that someone was using it.

**Export.** `scripts/export_winlog.ps1` is run by the user:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\export_winlog.ps1 -Start 2026-09-01 -End 2026-12-01
```

It reads the System and Application logs with `Get-WinEvent -FilterHashtable`
(filtered inside the event log service, so large logs stay fast) and writes one
JSON object per line, with only these fields: `time`, `log`, `record_id`,
`provider`, `event_id`, `level`, `app`. `app` is the executable file name for
crash and hang events only. The output goes to `AYIN_DATA_DIR\winlog` by default.
The opt-in `-IncludeMessage` switch adds a first-line message cut to 160
characters with user name, computer name, profile paths, SIDs, e-mail, IP and MAC
addresses replaced by placeholders; the connector scrubs it again on import.

**Import.** `ayin winlog import FILE...` validates every record against the
allow-list. Errors give the line number and field, never the value. The
deduplication key is log + record id + UTC time (record ids restart when a log is
cleared), so re-imports and overlapping exports are no-ops.

**Event-id mapping.** Windows event ids are only unique per provider, so
`connectors/winlog_events.toml` maps (log, provider, ids) to a type: `boot`,
`shutdown`, `unexpected_shutdown`, `sleep`, `wake`, `app_crash`, `app_hang`,
`update_installed`, `update_failed`. Everything else is kept as `other`. A user
file `winlog_events.toml` in the data directory overrides entries. Crashing
applications become `application` entities. Use `ayin winlog stats` to see which
frequent events are unmapped.

**Analyzers** (pure functions, explicit `as_of`, thresholds as keyword parameters):

| Analyzer | Output |
|---|---|
| `system_usage`, `usage_gaps` | Sessions from boot/wake to shutdown/sleep, time on per day and month; runs of days without use. Sessions with no end marker are marked as estimated. |
| `late_night` | Nights per week with the computer on during a night window (default 23:00-05:00): the last 3 weeks against the 8 before. |
| `unexpected_shutdowns` | Counts, trend, and clusters (2 or more within 7 days). |
| `recurring_crashes` | The same application crashing or hanging repeatedly (3 or more times on 2 or more days). |
| `rhythm_drift` | Weekly median first switch-on time shifting by an hour or more (days run 05:00 to 05:00). |

Below a minimum sample size an analyzer emits an `insufficient_data` finding with
the counts it has and needs, never a conclusion.

**Report.** The SYSTEM ACTIVITY section shows the month's time on, late nights and
unexpected shutdowns with their trends, clusters, crash episodes and gaps that
overlap the month, rhythm drift, and any not-enough-data lines.

### 6.7 Export structure inspector

`ayin inspect FILE` prints only the *shape* of a JSON, JSON Lines or ZIP export: key paths
(`Activity."Watch History".Items[].Date`), value types, record counts, array lengths, and
for strings a fixed shape hint (`datetime YYYY-MM-DD HH:MM:SS UTC`, `url`, `email-like`,
a length bucket, a "free text" flag). It never prints a value, not even a sample, so its
output is safe to share when designing a connector for a new export format. It needs no
data folder and writes nothing.

- **Keys can be data too.** Keys are printed only when they look like field names; dates,
  ids, handles, long names, generated names ("Chat History with ...") and large maps are
  collapsed to `*`. `--hide-keys` replaces every key by `<key N>`. A key that looks like an
  ordinary field name but holds a person's name cannot be detected, so use `--hide-keys`
  when in doubt.
- **Output guard.** After the report is built, any word that is not one of the tool's own
  words (or a deliberately printed key) and any run of four or more digits makes the command
  refuse to print anything.
- **ZIP files** are read entry by entry in memory and never extracted. Limits: the file size
  (`--max-size-mb`, default 200, checked before loading), the number of entries
  (`--max-entries`, default 50), and the total uncompressed size, which is also enforced
  while reading, so a misleading archive header cannot bypass it.
- The path syntax lives in `ayin/jsonpath.py` and is the one the upcoming per-platform
  mapping files use (`records`-style selectors by terminal key are in `ayin/social/select.py`).

### 6.8 Social exports (TikTok)

`ayin social import FILE` reads a platform data export (a `.json`, or a `.zip` holding exactly
one JSON file, read in memory and never extracted) into the event store; `ayin social stats`
prints, per stream, the record count, date span, distinct active days, a 24-bucket hour
histogram, and for direct messages the sent and received counts. No values are ever printed.

**Mappings.** A platform is described by a TOML file (`src/ayin/social/mappings/tiktok.toml`,
field names only; `AYIN_DATA_DIR/social/<platform>.toml` replaces it). Each stream selects its
list by the key it sits under, with optional `under` / `not_under` ancestor keys, because
exports bury the same list under different parent names. A selector that matches no list, or
two different lists, is an error naming the stream; byte-identical copies are accepted once
and reported. Only fields named in the mapping are ever read, and sections such as
`Profile Info`, `Settings` and `Autofill` are never searched.

**What is stored.** Time, type and a keyed hash (HMAC-SHA256, 128 bits) of the link, user name,
source, conversation or live room. Never message, comment or search text, IP addresses,
devices, or other people's names. For direct messages the sender is compared with the profile
user name in memory (NFKC, case-insensitive) and only `sent` / `received` is kept. Short
category fields (`enum`) are accepted only if they have at most the mapped number of distinct
values (a category set with more than 10 values must also repeat: on average at least 20
records per value, since free text rarely repeats); otherwise the whole import is refused, so
free text cannot slip in. The message gives counts, never values.

**Dry run.** `ayin social import FILE --dry-run` validates everything (selectors, enum rules,
user-name lookup, record errors, calibration) and prints *all* problems at once with per-stream
stats, without opening the database or creating the secret key. It exits 1 if a real import
would be refused.

**Tolerance.** Only the time is essential. A record is dropped (and reported as an error) only
when its time is missing or invalid, or a field holds the wrong kind of thing. If a link, source,
sender or value is merely empty, the event is kept without it (the occurrence counter in the
dedup key keeps it unique), a direct message with no sender gets direction `unknown`, and the
import prints a separate `kept, field empty` line per stream. Numeric fields given as text
(`"1,234"`, `" 12 "`) are accepted. Errors are summarised by stream, field and reason with
counts and the first three record numbers, biggest group first; no group hides another.

**Profile user name.** To tell sent from received direct messages, the importer looks for
`Profile Info` > `ProfileMap` > `userName` at any depth (exports wrap their sections in extra
layers), reading nothing else under `Profile Info`. If it is missing, empty or ambiguous, the
import stops and names the step that failed, never a value. For an export that has no profile
name, set an optional `username = "..."` in `AYIN_DATA_DIR/settings.toml`: it is used only when
the export has none, only in memory, and is never printed or stored in the database.

**The secret.** The hash key lives in `AYIN_DATA_DIR/social_secret.key` and is created on the
first import into a database without social data. **Back it up together with your database:**
if it is lost, hashes made with a new key would not match the stored ones, so Ayin refuses to
create a new key when social data exists and tells you to restore the file. A check value in
the database also catches a wrong key file.

**Time zones.** Export strings without a zone are read in the mapping's `assume_zone`
(default UTC; strings ending in ` UTC` are always UTC). Your own local offset is not guessed:
it is read from `AYIN_DATA_DIR/settings.toml` (`local_offset = "+01:00"`) and the import is
refused until it is set. At import Ayin also *reports* (never corrects) whether the zone fits:
the difference between a time string and its epoch value where a record holds both, and the
shift between the hour-of-day histograms of views and logins (expected 0).

**Idempotent, atomic.** The dedup key uses the raw time string from the file, the stream, the
keyed content hash and an occurrence counter, not the zone, so re-importing the same export
(or a zip of it) changes nothing, and re-importing after fixing a zone setting updates the
stored times of existing rows instead of duplicating them. Each import is a single
transaction: a failure leaves no partial import.

### 6.9 Social analysis

`ayin analyze` also analyses imported social data, with no LLM and no cross-stream guessing.
Each stream is its own coverage source (`social:views`, `social:dm`, ...), is analysed up to its
own last day, and every finding states the complete ISO weeks (or months) it used. The last
day of a stream is treated as possibly partial. Below the minimum window an analyzer emits an
`insufficient_data` finding with counts instead of a conclusion. All numbers are counts of
records logged in the export: the wording is "views logged" and "volume", never time watched.

| Finding | What it measures |
|---|---|
| `social_daily_volume`, `social_quiet_week` | Views logged per day, last 4 weeks vs the 8 before (±20%); weeks under 40% of the median week are listed as low-volume weeks (no cause suggested). |
| `social_late_night` | Weekly share of views logged 23:00-05:00 (+5 points), and median views logged 00:00-05:00 per night. |
| `social_rhythm_drift` | The longest quiet gap of each day (searched 12:00 to 12:00), weekly medians of its start and end; a shift of 60 minutes or more is flagged. A shift of 6 hours or more is not called a drift: it is reported as `unstable` (the gap moved between night and daytime), with both medians and counts of days whose gap started 00:00-10:00 vs outside. Not sleep. |
| `social_rewatch` | Share of views whose link hash was seen in the previous 28 days (+5 points). Needs a full look-back. |
| `social_sessions`, `social_long_session` | Estimated sessions (gap limit 10 min; minutes = last - first + 1) per week and long sessions (120+ estimated minutes) per week, with the 3 longest. Marked robust only when a 5-minute gap gives the same direction. |
| `social_checking_frequency` | Login events (likely app opens) per week, plus a diagnostic: the share of view sessions starting within 5 minutes after a login, against a chance level from session starts moved 3 hours earlier and later (30 sessions minimum). |
| `social_dm_rhythm` | Late-night share of sent messages, sent share, median active chats per week (all three always listed with their values). Unknown-direction messages are left out and counted. |
| `social_network_growth` | Followers and following added per complete month (last 3 vs 6 before, ±30%); the lists are snapshots of who is still there. |

Thresholds and windows are keyword parameters of the analyzer functions. `ayin report` shows a
SOCIAL ACTIVITY section: low-volume weeks of the month, then each trend as of the analysis date.

**Calibration.** `ayin social stats --gaps [--stream NAME]` prints only numbers: quantiles of the
seconds between consecutive records, and session counts with estimated minutes (median, p90,
max) for gap limits of 5, 10 and 30 minutes. It was used to choose the session gap.

### 6.10 Daily check-ins and associations

`ayin checkin` records mood and energy, each 1-5, one row per date; no free text. Pass
`--mood` and `--energy`, or answer two questions; `--date` fixes a missed day. A check-in made
before 05:00 counts for the previous date (the same 05:00 day boundary as the features), and
entering a date again updates it. The command prints only
`Saved check-in for DATE: N check-ins, M paired days (42 needed)`: values never appear in output,
errors or logs, and the prompt does not repeat an answer, right or wrong. The values are the
user's own, so `insights export` (which now includes the check-ins, format 2; format 1 files
still import) refuses to write inside the source repo. The evidence of a check-in finding is
the check-in date.

`ayin analyze` compares five daily features from the social data (views logged, late-night
share of views, estimated session minutes, start of the longest quiet gap, messages sent
late at night) with mood and energy, on the same day and the next day: up to 20 pairs. Days run
from 05:00 to 05:00; a day with no data, or only partly inside an export, is missing, not zero.

- **Method.** Spearman rank correlation over days in complete Monday-to-Sunday weeks, with a
  block permutation test that shuffles whole weeks of one series against the other (all
  orderings up to 7 weeks, 9,999 random ones beyond), so a weekday pattern shared by both
  series is not an association. A pair is reported only if |rho| is at least 0.3 and its
  p-value is within 0.05 divided by the number of pairs tested (Bonferroni). Each pair needs at
  least 21 days.
- **When a result is possible.** With B weeks the smallest p-value is 1/B!, so the first
  result is possible with 6 complete weeks (42 paired days); before that the finding is
  `insufficient_data` with counts.
- **Findings.** `checkin_association` per passing pair, and a `checkin_summary` stating how
  many pairs were tested and how many passed (also when none did). Every finding shows the
  number of tested pairs. The wording is "associated with", never "causes"; a note appears
  when the association is much weaker within weeks (a slow shift may explain it).
- **Report.** The CHECK-INS section shows counts and findings, never mood or energy values.
- **Limits.** Associations between two things that both drift slowly can look real; the
  within-weeks note is the check for that. On fake data with independent check-ins the
  false-positive rate across the whole set of pairs stays near 5%, as designed.

### 6.11 Several accounts per platform

A person can have two TikToks or two Google accounts. Every event belongs to an account
(`accounts` table); imports take `--account LABEL` (a new label creates the account; the label
is optional while the platform has exactly one account, and the first import creates
`<platform>-main`). Bank files and Windows logs get accounts too (`bank-main`, `windows-main`)
but have no identity to check.

- **Identity.** For social exports the identity is a keyed hash of the profile user name.
  The user name is compared in memory and never stored; labels are never printed next to
  identities. An export whose identity differs from the label's stored one, or that already
  belongs to another label, is refused with a fixed sentence. An account that has events but no
  stored identity (for example after the migration) accepts its first identity only from an
  export that shares records with those events; zero overlap is refused unless
  `--accept-new-identity` is given.
- **Analysis.** Every analyzer, the check-in features and the report use all accounts together
  by default, and the combined findings are byte-for-byte what they were with one account
  (a test compares fingerprints and payloads with golden values taken before accounts existed).
  For platforms with two or more accounts, each analyzer also runs per account (findings
  carry the account label, which is part of their fingerprint); `ayin report --by-account` shows them.
  Check-in correlations stay combined.
- **Own accounts.** A direct-message conversation records a keyed hash of its single other
  party. When that party is one of your own accounts, the messages are left out of the combined
  direct-message analysis (and counted in it) and kept in the per-account view.
- **Migration.** A version 0 database is upgraded when first opened: the file is copied with
  SQLite's backup API (`ayin.db.bak-v0`), the events table is rebuilt in one transaction, and
  `integrity_check`, `foreign_key_check` and the row counts of events, entities, links, insights
  and evidence must match before it commits; any difference rolls everything back. Existing
  events go to `<platform>-main` accounts; the TikTok account gets its identity at the next
  import of the same export.

### Google Takeout inspection

`ayin takeout inspect PATH...` reads Takeout zips (a folder, or the files; parts `-001`,
`-002`, ... are grouped and gaps reported) without extracting them and with bounded memory.
Only the YouTube, Chrome, My Activity and Fit members are opened (JSON streamed record by
record, CSV row by row); everything else is counted by extension and size. Product folders
print only from a fixed list (any other name is "other", also for translated folder names it
does not know). Field names print only if they are Google's own; others show as `<key N>`
unless `--show-keys` is given. It lists items that exist only as HTML and need a JSON
re-export. A stricter guard than `ayin inspect` refuses to print any word that is not part of
the tool's own vocabulary, short words included. It needs no data folder and writes nothing.

Extracted `Takeout` folders are read in place like zips. HTML activity pages (My Activity,
YouTube history) are read by a streaming, bounded-memory reader on the standard library: no
scripts run, nothing is fetched. The tool finds the repeating record element and prints the
structure of one record shape: tag paths, how often each part is present or empty, and its
kind (date, url, number, short/medium/long text). Class and attribute names follow the same
`<key N>` rule; links, titles and text are never printed, not even hosts. Dates are
recognised by shape only (English, French, Arabic month names, 12 or 24-hour clock, zone
form, numeric day/month order) and the report gives the shapes, the language, days spanned
and how many records had no recognisable date. Ambiguous zone abbreviations (IST, CST, BST,
AST) are flagged. CSV files report BOM and rows shorter or longer than the header.
Maps and Gmail activity are inspected for structure only and stay out of every connector.

For each HTML item it also prints a histogram of the action label (the first text of the first
content cell) and, for items that mix products, of the product named in the caption cell. Both
come from fixed English/French/Arabic tables and print in English; anything else prints as
`<label N>` or `<product N>` with its count (top 30). It reports how many records have exactly
one, several or no date-shaped text in the first content cell, proposes the timestamp rule (the
last date-shaped text with a time in that cell, chosen by shape; caption dates ignored), and
prints a 24-hour histogram, the active days and the first and last day (the only ISO dates the
guard lets through) per item and per product. Zones convert as in the zone policy; the local
offset comes from `--local-offset +HH:MM` or `settings.toml`, else hours print as written.

Three more diagnostics. Timestamp clustering, per item and per product: records, distinct
minutes, records per distinct minute for each hour, the share of records sharing their exact
minute with 5 or more others, and the five largest clusters (numbers only), to spot batch
logging. Duplicates between YouTube history and My Activity YouTube: records equal on time to
the second, action label and hashed link, with the counts unique to each side (numbers only).
The Profile and Account items are read for field names and types only, plus a count of file
names containing an `@` sign, to find where Takeout holds the account identity.

`--show-products` also prints the product names from caption cells that are not on the known
list, with counts, so they can be added to the table. **Its output is for your own terminal and
is not for pasting**; the report starts with a line saying so. Action labels never print.

Proposal for the Takeout connector: explicit offsets and unambiguous abbreviations convert to
UTC exactly; ambiguous abbreviations are skipped and counted unless set in `settings.toml`;
dates without a zone use `local_offset`, reported as a guess; unknown shapes are skipped and
counted. Event types come from the action label through a per-language table; unknown labels
count as "other". Other formats: ICS later (structure only); mbox, vCard, KML/KMZ/GeoJSON/GPX/TCX,
photos and videos are counted, never opened.

### 6.12 Google activity import

`ayin google import PATH --account google-main` turns Takeout activity into events of source
`google`: `search`, `visit`, `app_use`, `youtube_watch`, `youtube_search`, `ai_prompt`,
`chrome_visit` and `site_activity`. JSON and HTML give identical events and dedup keys (`google|type|UTC second|hashed
target`), so the two formats, overlapping exports and YouTube history against My Activity YouTube
never duplicate. Between the two formats of one account an event within 2 seconds of a stored one
with the same target is also taken as the same event and counted apart; the median difference
between the formats is reported, and a whole-hour median warns about a wrong zone.

- **Verb and type** come from the per-language label table and a fixed (product, verb) table;
  anything unknown is counted as "other" and skipped. Ads (including YouTube "From Google Ads"),
  Maps, Gmail, Photos, Drive and the Assistant are left out and counted; the Maps, Gmail, Photos
  and Assistant folders are never opened, `locationInfos` is never read.
- **Products.** Google Analytics becomes `site_activity` (its own stream: only a hashed target, no
  domain or title; listed in `rules.EXCLUDED_FROM_COMBINED`, so it stays out of any combined
  cross-source feature until validated). Images keeps only "Searched for" (as `search`); its other
  verbs are counted as left out. AI Mode is an `ai_prompt` like Gemini (time and verb only). Help
  is excluded. The report lists every product with its kept and left-out counts. Chrome history
  is read from `BrowserHistory.json` (or `History.json`); the Account product (it holds IP
  addresses) is never opened, and only the Profile JSON is read for the identity.
- **Unknown wording.** `ayin takeout inspect ... --show-verbs` (for your terminal only, marked NOT
  FOR PASTING) prints the leading 1 to 3 words of unrecognised action labels seen 20 times or
  more; the normal report only gives a per-product verb histogram of counts. Map phrases to a
  verb in `google_labels.toml` in the data folder (`[labels]`, `"phrase" = "searched"`; words:
  searched, used, visited, watched, viewed, prompted, ignore). Your phrases beat the built-in
  table and are used by both inspect and import. If more than 20% of the records of the included
  products have an unrecognised verb, the import is refused unless `--accept-unknown-verbs`; a
  dry run only warns.
- **Privacy.** Search terms, links, titles, channels and app names are keyed hashes (the same key
  file as the social import); visits keep the registrable domain in clear (a pinned Public Suffix
  List, MPL-2.0); `chrome_exclude.toml` in the data folder drops and counts domains (for Chrome
  and for visits). Gemini events keep only time and verb: no prompt, response, title or hash.
  App names are hashed; the category (social, messaging, ...) comes from `app_categories.toml` and
  is stored in clear, your own `google_app_categories.toml` beats it, and apps listed in
  `google_apps_clear.toml` are also stored by name.
- **Times.** JSON is exact UTC. HTML follows the zone policy: an explicit offset or unambiguous
  abbreviation is exact, ambiguous ones (IST, CST, BST, AST) are skipped and counted unless set
  under `[takeout.zones]` in `settings.toml`, a date with no zone uses `local_offset` (counted as
  a guess). Play Store and Android "Used" records are stored with `ts_precision = 'day'` because
  Google logs them in batches: analyses must not use their hour.
- **Accounts.** A label per account. An import where 5% or more of its keys (and at least 50)
  already exist under another Google account is refused unless `--accept-overlap` is given. The
  identity is a keyed hash of the first Profile e-mail (lower case; for gmail.com also without
  dots and "+tag"); the address, name and gender are never stored or printed. A different
  identity under a label, or one identity under two labels, is refused; an account with events
  but no identity gets one only from an export that shares events with it (else
  `--accept-new-identity`). An export with no Profile imports with the note "identity not checked
  (no Profile in this export)" and keeps the overlap guard. `ayin accounts` shows whether an
  identity is stored.
- **Safety.** One transaction; an unreadable file refuses the whole import; dry runs touch
  neither the database nor the key; memory is bounded by streaming (only the account's stored
  keys are held). Nothing printed is a value: counts, fixed words, days and hours.

---

## 7. Privacy and Security Model

- All data stays on the local machine. Application code makes no network calls.
- The private data directory is set only through `AYIN_DATA_DIR`, read in one
  module. The CLI refuses to start if it is unset, missing, or inside the source
  repository (symlinks and junctions are resolved).
- The repository contains **synthetic data only**. The development workflow
  never exposes real data to the coding assistant.
- Import errors and profile errors never echo cell contents.
- The Windows log export script writes only allow-listed fields (no user names,
  computer names or message bodies by default), refuses to write inside the
  repository, and is run by the user, never by Ayin. The connector rejects any
  field outside the allow-list.
- Export refuses to write inside the repository and will not overwrite an
  existing file without `--force`.
- Tests clear `AYIN_DATA_DIR` automatically, so they cannot load a developer's
  real rules.
- Disk encryption (BitLocker) is recommended for the data directory.

---

## 8. Testing and Quality

- **1500 automated tests**, linted with ruff, sockets disabled during tests.
- **Ground-truth testing.** A synthetic 12-month dataset contains planted
  patterns, and tests assert that each one is detected and that normal months
  produce no false alarms.
- **Windows logs** have their own fake generator (about 3 months with late nights
  rising, one application crashing repeatedly, two unexpected shutdowns in a week,
  and a week without use), tests for each pattern, and static tests on the export
  script (field list, no `Where-Object`, parses without running).
- **End-to-end tests** run the real CLI in a temporary data directory, plus a
  subprocess smoke test.
- **Property-style guarantees:** idempotent linking, no-op re-import,
  rebuild-stable fingerprints, deterministic reports.

### Validation on synthetic data

| Planted pattern | Result |
|---|---|
| Subscription price increase | Detected: 29.900 to 34.900 TND (+16.7%), effective 2026-08-12 |
| Missed salary (June) | Reported as `missed_recurring`; June income shown as 0 |
| Weekly habit with two skipped weeks | Detected as weekly, variable; skipped weeks not reported as missed |
| One-off large purchase | Only anomaly in the year, 59.5x the median |
| False positives | None among 5 detected recurring series; no month-level anomalies |

The cash-flow projection for the synthetic data returns an expected net of
+1,440 TND over the next three months, within a range of +578 to +2,448 TND, and
lists six assumptions.

---

## 9. Key Engineering Decisions

| Decision | Rationale |
|---|---|
| Integer minor units for money | Eliminates floating-point drift; supports 3-decimal currencies. |
| Content-based dedup keys | Overlapping statements merge cleanly; identical same-day purchases are preserved. |
| `ts_utc` for sorting, local `ts` for analysis | Correct ordering across offsets; correct month and weekday logic. |
| Fingerprint from identity, not numbers | Dismissals and notes persist as data grows. |
| Evidence by `(source, account, dedup_key)` | Survives database rebuilds, unlike auto-increment IDs. |
| Median and MAD instead of mean and standard deviation | One large purchase cannot hide itself by inflating the average. |
| Rules before AI for entity resolution | Fast, exact, debuggable; the model handles only the leftovers, with results cached and labeled. |
| Pure analyzers with explicit `as_of` | Deterministic and testable without a database or clock. |
| Standard library only (`argparse`, `tomllib`, `sqlite3`) | Minimal dependency surface for a privacy-sensitive tool. |

---

## 10. Technology Stack

**Implemented:** Python 3.11+ (developed on 3.12), SQLite, `argparse`,
`tomllib`, pytest, pytest-socket, ruff, Git.

**Planned:** Ollama with a small quantized local model, SQLite FTS5 for text
search, GitHub Actions for CI, Docker for reproducible runs, a lightweight local
web dashboard.

### Target environment

The system is designed for modest consumer hardware: a 6-core laptop CPU,
16 GB RAM and a GPU with 4 GB of VRAM (Windows 10). This constrains the AI layer
to small quantized models (about 3-4B parameters) that fit entirely in VRAM.
That is a deliberate reason for the architecture: the model receives compact,
structured findings, never raw rows, and never does arithmetic.

---

## 11. Usage

```powershell
# one-time setup
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

# private data directory (outside the repository)
$env:AYIN_DATA_DIR = "D:\ayin-data"

# pipeline
python -m ayin import statement.csv --profile my_bank
python -m ayin link
python -m ayin unmatched
python -m ayin analyze
python -m ayin report --month 2026-09

# Windows system logs (export first, with your own PowerShell session)
powershell -ExecutionPolicy Bypass -File scripts\export_winlog.ps1
python -m ayin winlog import "$env:AYIN_DATA_DIR\winlog\winlog_2026-09-01_2026-12-01.jsonl"
python -m ayin winlog stats
python -m ayin analyze
python -m ayin report --month 2026-10
python -m ayin insights list
python -m ayin insights dismiss 3f9a1c

# look at the structure of an export (JSON, JSONL or ZIP) without showing any value
python -m ayin inspect export.zip
python -m ayin inspect export.json --hide-keys

# social export (set local_offset in $env:AYIN_DATA_DIR\settings.toml first)
python -m ayin social import tiktok_export.zip
python -m ayin social stats
```

Illustrative report excerpt (synthetic data):

```
AYIN MONTHLY REPORT  2026-09
SUMMARY (TND)
  Income        +3,200.000
  By category:  housing -900.000, home -2,450.000, ...
ANOMALIES IN 2026-09
  Meubles Carthage  -2,450.000  (59.5x category baseline)   [a1b2c3d4]
```

---

## 12. Roadmap

1. **Local explanation layer.** Feed stored findings to a local model with
   structured (JSON-schema) output to produce explanations and suggested
   actions. A validator rejects any output containing a number that does not
   exist in the source finding. A small evaluation set tracks quality.
2. **More connectors.** Git activity, exported e-mail and chat
   archives, and a manual log for other domains such as career pipeline tracking
   (applications, responses, follow-ups, skills demanded by saved job postings).
3. **Search.** SQLite FTS5 for full-text search over messages and notes, then
   embeddings for semantic questions.
4. **Hardening.** Per-currency anomaly thresholds, bi-weekly cadence detection,
   per-bank noise-prefix stripping, shadowed-rule warnings, minimum-sample-size
   guards on statistics, schema migrations via `PRAGMA user_version`.
5. **Delivery.** CI on every push, Docker image, installable `ayin` entry point,
   and a local dashboard.

---

## 13. Known Limitations

- Validated on synthetic data; thresholds will need tuning on real data.
- A merchant with both a subscription and occasional purchases is not yet split
  into two series.
- If every value in a category is identical and the ratio fallback does not
  apply, no anomaly can be detected.
- The cash-flow projection shows net movement, not a balance, because bank
  exports used so far contain no starting balance.
- Review decisions live in the same database file as the events; use
  `insights export` before deleting it.
- Two connectors exist so far (bank CSV and Windows event log).
- Windows log "on" time is power state, not presence. Fast Startup and Modern
  Standby change which events Windows records; check `ayin winlog stats` on a
  first real export before trusting session numbers.
- Unexpected shutdowns are dated when Windows reports them (at the next boot).

---

## 14. Development Process

The project was developed incrementally: design first, then implementation in
small steps, each ending with a passing test suite and a clean linter before
the next began. AI coding assistants were used during implementation;
requirements, architecture, review, acceptance of changes and testing were
directed by the author. Commits are scoped to logical units.
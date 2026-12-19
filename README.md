# Ayin: Local-First Personal Data Intelligence

> **Ayin** comes from the Phoenician/Punic word *ʿyn*, "eye" (cf. Arabic عين).
> A system that lets an individual see their own data clearly, on their own machine.

| | |
|---|---|
| **Author** | Mohamed Mokhtar Snoussi |
| **Version** | 0.1 (core pipeline) |
| **Language** | Python 3.11+ |
| **Storage** | SQLite |
| **Last updated** | November 2026 |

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
| Additional connectors (system logs, Git, e-mail, chats) | Planned |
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
 (more later)      profile +          (timeline)             over Txn list        (new / accepted /
                   parser                  |                 - monthly summary     dismissed)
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
  connectors/            CSV bank connector, bank profiles (repo + user TOML)
  merchants/             normalizer, rules engine, entity linker
  analysis/              findings, money helpers, statistics, analyzers, pipeline
  insights/              persistence and review workflow
  report.py              deterministic text report
  cli.py, __main__.py    command-line interface
  generators/            synthetic data generators
samples/                 synthetic data only (never real data)
tests/                   unit and end-to-end tests
```

---

## 5. Data Model

| Table | Purpose |
|---|---|
| `events` | Unified timeline. Every record from every source, in one shape. |
| `import_batches` | One row per imported file (hash, profile, parser version). |
| `entities` | Things in the user's world: merchants, counterparties, accounts. |
| `event_entities` | Links events to entities, with method (`rule`, `manual`, `llm`) and reason. |
| `analysis_runs` | One row per analysis run. |
| `insights` | Saved findings, keyed by fingerprint, with status and user note. |
| `insight_evidence` | Which transactions support each insight. |

Notable columns in `events`:

- `ts` (local wall-clock time), `tz_offset`, `ts_utc` (used for sorting),
  and `ts_precision` (`day` or `second`), because bank exports carry dates only.
- `amount_minor` (integer) with `currency`, enforced by a `CHECK` constraint.
- `value` / `unit` for non-monetary numbers (durations, counts).
- `dedup_key`, `source_file`, `source_line`, `import_batch_id` for provenance.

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
dismissed insight stays dismissed. Evidence is stored as `(source, dedup_key)`
pairs rather than auto-incremented event IDs, so insights survive a rebuild of
the event table. A test imports files in reverse order into a fresh database and
verifies identical fingerprints and a byte-identical report. A failed run saves
nothing (single transaction).

Review decisions can be exported to and imported from a JSON file.

### 6.5 Reporting and CLI

The report is plain text produced by code alone. It contains the monthly
summary, recurring items, price changes, missed payments, anomalies and the
projection with its assumptions. Each line ends with a short insight ID that can
be passed to `accept` or `dismiss`.

| Command | Purpose |
|---|---|
| `import FILE... --profile NAME` | Import statements. |
| `link` | Match transactions to entities; show conflicts. |
| `unmatched` | List unrecognized descriptions. |
| `analyze [--as-of DATE]` | Run analyzers and save insights. |
| `report [--month YYYY-MM]` | Print the monthly report. |
| `insights list / accept / dismiss` | Review insights (git-style ID prefixes). |
| `insights export / import FILE` | Back up review decisions. |

`--as-of` defaults to the date of the last transaction, not today's date, so a
statement that ends before the export date does not generate false
"missed payment" alerts.

---

## 7. Privacy and Security Model

- All data stays on the local machine. Application code makes no network calls.
- The private data directory is set only through `AYIN_DATA_DIR`, read in one
  module. The CLI refuses to start if it is unset, missing, or inside the source
  repository (symlinks and junctions are resolved).
- The repository contains **synthetic data only**. The development workflow
  never exposes real data to the coding assistant.
- Import errors and profile errors never echo cell contents.
- Export refuses to write inside the repository and will not overwrite an
  existing file without `--force`.
- Tests clear `AYIN_DATA_DIR` automatically, so they cannot load a developer's
  real rules.
- Disk encryption (BitLocker) is recommended for the data directory.

---

## 8. Testing and Quality

- **213 automated tests**, linted with ruff, sockets disabled during tests.
- **Ground-truth testing.** A synthetic 12-month dataset contains planted
  patterns, and tests assert that each one is detected and that normal months
  produce no false alarms.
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
| Evidence by `(source, dedup_key)` | Survives database rebuilds, unlike auto-increment IDs. |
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
python -m ayin insights list
python -m ayin insights dismiss 3f9a1c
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
2. **More connectors.** Windows Event Log, Git activity, exported e-mail and chat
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
- Only one connector (bank CSV) exists so far.

---

## 14. Development Process

The project was developed incrementally: design first, then implementation in
small steps, each ending with a passing test suite and a clean linter before
the next began. AI coding assistants were used during implementation;
requirements, architecture, review, acceptance of changes and testing were
directed by the author. Commits are scoped to logical units.
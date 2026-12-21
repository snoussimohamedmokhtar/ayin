-- Ayin unified events schema.
-- All connectors write into `events`. Numbers are computed by code
-- (SQL/pandas), never by the LLM.

PRAGMA foreign_keys = ON;

-- One row per imported source file. Lets us detect re-imports (same file
-- hash + parser) and trace every event back to the file/parser that
-- produced it.
CREATE TABLE IF NOT EXISTS import_batches (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source          TEXT    NOT NULL,   -- e.g. 'bank_csv'
    profile         TEXT    NOT NULL,   -- bank/connector profile name, e.g. 'biat_tn'
    parser_version  TEXT    NOT NULL,   -- connector code version, for re-parse decisions
    file_path       TEXT    NOT NULL,   -- path as given at import time (outside repo)
    file_hash       TEXT    NOT NULL,   -- sha256 of file contents
    row_count       INTEGER,
    imported_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_import_batches_file
    ON import_batches(file_hash, profile);

-- One row per account of a person on a platform (two Google accounts, two TikToks...).
-- `label` is chosen by the user. `identity_hash` is a keyed hash of the identity found in
-- the export (never the identity itself); NULL while not known, always NULL for sources
-- without an identity (bank files, Windows logs).
CREATE TABLE IF NOT EXISTS accounts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    platform        TEXT    NOT NULL,   -- 'tiktok', 'bank', 'windows', ...
    label           TEXT    NOT NULL UNIQUE,
    identity_hash   TEXT,
    created_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_identity
    ON accounts(platform, identity_hash) WHERE identity_hash IS NOT NULL;

CREATE TABLE IF NOT EXISTS events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,

    -- When. ts is local wall-clock time, no offset baked in
    -- (e.g. '2026-11-21T00:00:00'); tz_offset carries the offset
    -- (e.g. '+01:00') that applied at that instant. ts_utc is the
    -- same instant converted to UTC (ISO 8601, 'Z' suffixed) and is
    -- what all sorting and indexing uses, so comparisons are never
    -- skewed by DST or per-row offset differences. ts_precision
    -- records how much of that we actually know, since bank CSVs
    -- are day-only.
    ts              TEXT    NOT NULL,
    tz_offset       TEXT    NOT NULL,
    ts_utc          TEXT    NOT NULL,
    ts_precision    TEXT    NOT NULL DEFAULT 'day'
                        CHECK (ts_precision IN ('day', 'second')),

    -- Where it came from / what it is.
    source          TEXT    NOT NULL,  -- e.g. 'bank_csv', 'winlog', 'chat_export'
    type            TEXT    NOT NULL,  -- e.g. 'transaction', 'login', 'message'

    -- Monetary value: integer minor units + currency, never float, so
    -- e.g. TND (3 decimals) and EUR (2 decimals) both stay exact.
    amount_minor    INTEGER,
    currency        TEXT,               -- ISO 4217, e.g. 'TND', 'EUR'

    -- Non-money numeric value (duration, count, reading, ...).
    value           REAL,
    unit            TEXT,               -- e.g. 'minutes', 'kWh', 'count'

    text            TEXT,               -- human-readable description/snippet
    metadata        TEXT    NOT NULL DEFAULT '{}',  -- connector-specific JSON

    -- Dedup / provenance. dedup_key must be unique per source file (it
    -- includes a per-file occurrence counter or a bank reference id) so
    -- two identical same-day transactions are NOT collapsed into one.
    dedup_key       TEXT    NOT NULL,
    source_file     TEXT    NOT NULL,   -- file path/name the row came from
    source_line     INTEGER,            -- 1-based line number within that file
    import_batch_id INTEGER REFERENCES import_batches(id),
    account_id      INTEGER NOT NULL REFERENCES accounts(id),

    created_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),

    CHECK (
        (amount_minor IS NULL OR currency IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_events_ts_utc ON events(ts_utc);
CREATE INDEX IF NOT EXISTS idx_events_source ON events(source);
CREATE INDEX IF NOT EXISTS idx_events_type   ON events(type);

-- Dedup is scoped to (source, account, dedup_key): the key itself is only promised
-- unique within the file/source it was computed from, and two accounts are separate.
CREATE UNIQUE INDEX IF NOT EXISTS idx_events_dedup
    ON events(source, account_id, dedup_key);
CREATE INDEX IF NOT EXISTS idx_events_account ON events(account_id);

-- --- Ontology: entities and their links to events. ---

CREATE TABLE IF NOT EXISTS entities (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT    NOT NULL,   -- e.g. 'merchant', 'counterparty', 'person', 'device'
    canonical_name  TEXT    NOT NULL,
    category        TEXT,               -- e.g. 'groceries', 'income'; NULL if not applicable
    metadata        TEXT    NOT NULL DEFAULT '{}',
    created_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_entities_kind_name
    ON entities(kind, canonical_name);

CREATE TABLE IF NOT EXISTS event_entities (
    event_id        INTEGER NOT NULL REFERENCES events(id),
    entity_id       INTEGER NOT NULL REFERENCES entities(id),
    role            TEXT    NOT NULL,   -- e.g. 'merchant', 'counterparty', 'actor'
    -- How the link was made. Rule links are recomputed on every linking
    -- run; manual links are never touched by automation; llm links are
    -- suggestions and must stay distinguishable from rule matches.
    method          TEXT    NOT NULL CHECK (method IN ('rule', 'manual', 'llm')),
    detail          TEXT,               -- why, e.g. 'keyword:CARREFOUR'
    PRIMARY KEY (event_id, entity_id, role)
);

-- At most one merchant and at most one counterparty per event. Other
-- roles (e.g. chat recipients) may legitimately have several entities.
CREATE UNIQUE INDEX IF NOT EXISTS idx_event_entities_one_per_role
    ON event_entities(event_id, role) WHERE role IN ('merchant', 'counterparty');

CREATE INDEX IF NOT EXISTS idx_event_entities_entity
    ON event_entities(entity_id);

-- --- Analysis results: findings persisted as reviewable insights. ---

-- One row per `ayin analyze` run. The latest run defines which insights are
-- "current"; older ones stay (with their status) but are hidden by default.
CREATE TABLE IF NOT EXISTS analysis_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    as_of           TEXT    NOT NULL,   -- local date the analysis was made "as of"
    ran_at          TEXT    NOT NULL,
    data_start      TEXT,               -- first / last transaction day analysed
    data_end        TEXT,
    txn_count       INTEGER NOT NULL,
    finding_count   INTEGER NOT NULL
);

-- Per run and source label ('bank_csv', 'winlog', ...): the data range seen,
-- and the as-of date that source's analyzers used (the earlier of the run's
-- as_of and the source's last day of data).
CREATE TABLE IF NOT EXISTS analysis_run_sources (
    run_id          INTEGER NOT NULL REFERENCES analysis_runs(id),
    source          TEXT    NOT NULL,
    data_start      TEXT    NOT NULL,
    data_end        TEXT    NOT NULL,
    event_count     INTEGER NOT NULL,
    as_of           TEXT    NOT NULL,
    PRIMARY KEY (run_id, source)
);

-- One row per distinct finding fingerprint. Re-running analysis refreshes
-- payload/last_seen but never status or note: a dismissed insight stays dismissed.
CREATE TABLE IF NOT EXISTS insights (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint     TEXT    NOT NULL UNIQUE,
    type            TEXT    NOT NULL,   -- finding type, e.g. 'anomaly'
    currency        TEXT,
    period_start    TEXT    NOT NULL,
    period_end      TEXT    NOT NULL,
    payload         TEXT    NOT NULL,   -- JSON: {numbers, summary, assumptions}
    status          TEXT    NOT NULL DEFAULT 'new'
                        CHECK (status IN ('new', 'accepted', 'dismissed')),
    note            TEXT,
    first_seen      TEXT    NOT NULL,
    last_seen       TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,   -- content, status or note last changed
    last_run_id     INTEGER NOT NULL REFERENCES analysis_runs(id),
    account         TEXT                -- account label for a per-account finding, else NULL
);

CREATE INDEX IF NOT EXISTS idx_insights_period ON insights(period_start);

-- Evidence as (source, account label, dedup_key): these survive rebuilding the events
-- table, unlike autoincrement event ids. Deliberately no FK to events; join through the
-- unique (source, account, dedup_key) index when the events are needed.
CREATE TABLE IF NOT EXISTS insight_evidence (
    insight_id      INTEGER NOT NULL REFERENCES insights(id) ON DELETE CASCADE,
    source          TEXT    NOT NULL,
    account         TEXT    NOT NULL DEFAULT '',
    dedup_key       TEXT    NOT NULL,
    PRIMARY KEY (insight_id, source, account, dedup_key)
);

-- Small key/value facts about this database (e.g. a check value for the social hash key).
CREATE TABLE IF NOT EXISTS app_meta (
    name  TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Daily check-ins: mood and energy, 1-5, one row per date (local calendar date, with the
-- day starting at 05:00). No free text, by design.
CREATE TABLE IF NOT EXISTS checkins (
    date        TEXT    PRIMARY KEY,
    mood        INTEGER NOT NULL CHECK (mood BETWEEN 1 AND 5),
    energy      INTEGER NOT NULL CHECK (energy BETWEEN 1 AND 5),
    created_at  TEXT    NOT NULL
);

-- Raw source tables: each holds a source exactly as Clipper delivered it.
-- Nothing derived lives here; boardings and totals are rebuilt from them.

-- Clipper's ride-history CSV, one row per TRIP ID. Clipper can re-send a row
-- with a corrected fare or exit, so an import updates the row and last_seen.
CREATE TABLE IF NOT EXISTS raw_csv (
    trip_id         TEXT PRIMARY KEY,
    account_number  TEXT NOT NULL,
    start_datetime  TEXT,
    end_datetime    TEXT,
    start_location  TEXT,
    end_location    TEXT,
    fare            REAL,
    operator        TEXT,
    pass_type       TEXT,
    first_seen      TEXT NOT NULL DEFAULT (datetime('now')),
    last_seen       TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS raw_csv_account_idx
    ON raw_csv(account_number, start_datetime);

-- Rows of Clipper "Card Transaction History" PDFs, as printed. The text
-- columns are verbatim; ts is the printed date parsed to ISO 8601.
CREATE TABLE IF NOT EXISTS raw_statement (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_number  TEXT NOT NULL,
    card_serial     TEXT NOT NULL,
    ts              TEXT NOT NULL,
    txn_datetime    TEXT NOT NULL,
    txn_type        TEXT NOT NULL,
    participant     TEXT NOT NULL DEFAULT '',
    product         TEXT NOT NULL DEFAULT '',
    location        TEXT NOT NULL DEFAULT '',
    route           TEXT NOT NULL DEFAULT '',
    txn_value       TEXT NOT NULL DEFAULT '',
    remaining_value TEXT NOT NULL DEFAULT '',
    source_file     TEXT,
    imported_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Overlapping statement files print the same row twice, sometimes wrapped
-- differently; keep one. The balance after each row tells repeats apart.
CREATE UNIQUE INDEX IF NOT EXISTS raw_statement_row_idx ON raw_statement(
    card_serial, ts, txn_type, txn_value, remaining_value
);

CREATE INDEX IF NOT EXISTS raw_statement_account_idx
    ON raw_statement(account_number, ts);

-- Clipper monthly-statement rows as an older version of this app parsed
-- them. They name no card, so account_number is the card the importer
-- assigned them to. "Manual entry" rows were typed in by hand, and
-- category is kept only for them, since it is all they say about the ride.
CREATE TABLE IF NOT EXISTS raw_monthly (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_number  TEXT NOT NULL,
    ts              TEXT NOT NULL,
    txn_datetime    TEXT NOT NULL,
    txn_type        TEXT NOT NULL,
    location        TEXT NOT NULL DEFAULT '',
    route           TEXT NOT NULL DEFAULT '',
    product         TEXT NOT NULL DEFAULT '',
    debit           TEXT NOT NULL DEFAULT '',
    credit          TEXT NOT NULL DEFAULT '',
    balance         TEXT NOT NULL DEFAULT '',
    manual_category TEXT,
    source_file     TEXT,
    source_row      INTEGER NOT NULL,
    imported_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Re-importing the same file is a no-op.
CREATE UNIQUE INDEX IF NOT EXISTS raw_monthly_row_idx
    ON raw_monthly(account_number, source_file, source_row);

CREATE INDEX IF NOT EXISTS raw_monthly_account_idx
    ON raw_monthly(account_number, ts);

-- Every CSV row the old ingest stored already has its TRIP ID.
INSERT OR IGNORE INTO raw_csv (
    trip_id, account_number, start_datetime, end_datetime, start_location,
    end_location, fare, operator, pass_type, first_seen, last_seen
)
SELECT trip_id, account_number, start_datetime, end_datetime, start_location,
       end_location, fare, operator, pass_type,
       COALESCE(created_at, datetime('now')), COALESCE(created_at, datetime('now'))
FROM trips
WHERE trip_id IS NOT NULL;

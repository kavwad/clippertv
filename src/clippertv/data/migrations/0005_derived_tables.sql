-- Derived tables, rebuilt from the raw tables after every import
-- (clippertv.derive.rebuild). Never edit them by hand: a rebuild replaces them.

CREATE TABLE IF NOT EXISTS boardings (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_number  TEXT NOT NULL,
    ts              TEXT NOT NULL,
    operator        TEXT NOT NULL,
    mode            TEXT NOT NULL,
    location        TEXT,
    end_location    TEXT,
    route           TEXT,
    fare            REAL NOT NULL,
    source          TEXT NOT NULL,
    source_ref      TEXT NOT NULL,
    journey         INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS boardings_account_idx ON boardings(account_number, ts);

CREATE TABLE IF NOT EXISTS purchases (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_number  TEXT NOT NULL,
    ts              TEXT NOT NULL,
    kind            TEXT NOT NULL,
    product         TEXT NOT NULL,
    amount          REAL NOT NULL,
    category        TEXT NOT NULL,
    source          TEXT NOT NULL,
    source_ref      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS purchases_account_idx ON purchases(account_number, ts);

-- Per card, month and category. spend = fares + passes + adjustments.
-- A journey counts in the month and category of its first boarding.
CREATE TABLE IF NOT EXISTS monthly_totals (
    account_number  TEXT NOT NULL,
    period          TEXT NOT NULL,
    category        TEXT NOT NULL,
    boardings       INTEGER NOT NULL,
    journeys        INTEGER NOT NULL,
    fares           REAL NOT NULL,
    passes          REAL NOT NULL,
    adjustments     REAL NOT NULL,
    PRIMARY KEY (account_number, period, category)
);

-- When the derived tables were last rebuilt, and from how many raw rows.
CREATE TABLE IF NOT EXISTS rebuild_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    finished_at     TEXT NOT NULL,
    boardings       INTEGER NOT NULL,
    purchases       INTEGER NOT NULL
);

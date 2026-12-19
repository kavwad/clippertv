-- Baseline: the schema as it stood when the migration runner was added.
-- Every statement is IF NOT EXISTS, so it is a no-op on the production
-- database, which already has these tables.

CREATE TABLE IF NOT EXISTS trips (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_number  TEXT NOT NULL,
    trip_id         TEXT,
    start_datetime  TEXT NOT NULL,
    end_datetime    TEXT,
    start_location  TEXT,
    end_location    TEXT,
    fare            REAL,
    operator        TEXT NOT NULL,
    pass_type       TEXT,
    created_at      TEXT DEFAULT (datetime('now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_trip_id ON trips(trip_id) WHERE trip_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_account_number ON trips(account_number);

CREATE INDEX IF NOT EXISTS idx_start_datetime ON trips(start_datetime);

CREATE TABLE IF NOT EXISTS manual_trips (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_number  TEXT NOT NULL,
    trip_id         TEXT,
    start_datetime  TEXT NOT NULL,
    end_datetime    TEXT,
    start_location  TEXT,
    end_location    TEXT,
    fare            REAL,
    operator        TEXT NOT NULL,
    pass_type       TEXT,
    created_at      TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS users (
    id                      TEXT PRIMARY KEY,
    email                   TEXT UNIQUE NOT NULL,
    password_hash           TEXT NOT NULL,
    name                    TEXT,
    credentials_encrypted   TEXT,
    needs_reauth            INTEGER DEFAULT 0,
    display_categories      TEXT,
    created_at              TEXT DEFAULT (datetime('now')),
    updated_at              TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS users_email_idx ON users(email);

CREATE TABLE IF NOT EXISTS clipper_cards (
    id                      TEXT PRIMARY KEY,
    user_id                 TEXT NOT NULL,
    account_number          TEXT NOT NULL,
    rider_name              TEXT NOT NULL,
    created_at              TEXT DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX IF NOT EXISTS clipper_cards_user_account_idx ON clipper_cards(user_id, account_number);

CREATE INDEX IF NOT EXISTS clipper_cards_user_id_idx ON clipper_cards(user_id);

CREATE TABLE IF NOT EXISTS comparison_shares (
    id                      TEXT PRIMARY KEY,
    inviter_user_id         TEXT NOT NULL,
    invitee_email           TEXT NOT NULL,
    invitee_user_id         TEXT,
    status                  TEXT NOT NULL DEFAULT 'pending',
    created_at              TEXT DEFAULT (datetime('now')),
    accepted_at             TEXT,
    FOREIGN KEY (inviter_user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (invitee_user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX IF NOT EXISTS comparison_shares_pair_idx ON comparison_shares(inviter_user_id, invitee_email);

CREATE INDEX IF NOT EXISTS comparison_shares_invitee_email_idx ON comparison_shares(invitee_email);

CREATE TABLE IF NOT EXISTS category_rules (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    operator  TEXT NOT NULL,
    location  TEXT NOT NULL DEFAULT '',
    category  TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_category_rule ON category_rules(operator, location);

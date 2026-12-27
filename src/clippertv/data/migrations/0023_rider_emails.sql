-- Which emails a rider gets (no row: all of them), and the secret in their
-- unsubscribe links.
CREATE TABLE email_settings (
    user_id  TEXT PRIMARY KEY,
    token    TEXT NOT NULL UNIQUE,
    month    INTEGER NOT NULL DEFAULT 1,
    race     INTEGER NOT NULL DEFAULT 1,
    account  INTEGER NOT NULL DEFAULT 1
);

-- Every email sent or tried. ``key`` says what it was about, so the same thing
-- is never sent twice.
CREATE TABLE email_log (
    key          TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL,
    kind         TEXT NOT NULL,
    status       TEXT NOT NULL,
    claim        TEXT NOT NULL,
    attempts     INTEGER NOT NULL DEFAULT 1,
    at           TEXT NOT NULL,
    provider_id  TEXT
);
CREATE INDEX email_log_user_idx ON email_log(user_id);

-- When a first import finished, and when its rider next opened the dashboard
-- (UTC). NULL for everyone imported before this.
ALTER TABLE users ADD COLUMN import_done_at TEXT;
ALTER TABLE users ADD COLUMN import_seen_at TEXT;

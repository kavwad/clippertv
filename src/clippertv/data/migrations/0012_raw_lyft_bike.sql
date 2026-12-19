-- Lyft Bike (formerly Bay Wheels) emails, exactly as delivered: ride receipts,
-- weekly bills and membership renewals. body is the email's text with the
-- markup stripped; nothing parsed out of it is stored here. The rebuild
-- reads ride and renewal receipts into boardings and purchases.
--
-- Lyft Bike rides belong to a person, not a Clipper card, so rows carry the
-- user they were imported for.
CREATE TABLE IF NOT EXISTS raw_lyft_email (
    message_id      TEXT PRIMARY KEY,
    user_id         TEXT NOT NULL,
    received_at     TEXT NOT NULL,
    sender          TEXT NOT NULL DEFAULT '',
    subject         TEXT NOT NULL DEFAULT '',
    body            TEXT NOT NULL,
    first_seen      TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS raw_lyft_email_user_idx
    ON raw_lyft_email(user_id, received_at);

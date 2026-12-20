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

-- Rows of lyft_bike_scooters.csv from a rider's Lyft data download
-- (account.lyft.com/privacy/data), as delivered: times are the file's UTC
-- text, '' where it is blank. It has every ride back to the account's first,
-- with places as coordinates, but no price, ride id or station name.
-- Re-importing the same file, or a later one that repeats rows, is a no-op.
CREATE TABLE IF NOT EXISTS raw_lyft_ride (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id                     TEXT NOT NULL,
    reserved_at                 TEXT NOT NULL DEFAULT '',
    cancelled_at                TEXT NOT NULL DEFAULT '',
    unlocked_at                 TEXT NOT NULL DEFAULT '',
    dropped_off_at              TEXT NOT NULL DEFAULT '',
    start_lat                   TEXT NOT NULL DEFAULT '',
    start_lng                   TEXT NOT NULL DEFAULT '',
    destination_lat             TEXT NOT NULL DEFAULT '',
    destination_lng             TEXT NOT NULL DEFAULT '',
    distance_travelled_meters   TEXT NOT NULL DEFAULT '',
    imported_at                 TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX IF NOT EXISTS raw_lyft_ride_row_idx
    ON raw_lyft_ride(user_id, reserved_at, unlocked_at);

-- A Lyft Bike ride with no receipt is priced from the rider's nearest
-- receipt or the published rate (derive/bike_prices.py); 1 marks that fare
-- as an estimate.
ALTER TABLE boardings ADD COLUMN fare_estimated INTEGER NOT NULL DEFAULT 0;

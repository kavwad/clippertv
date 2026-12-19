-- Contactless bank cards (a credit or debit card, or a phone wallet, tapped
-- on a Clipper reader). Their rides aren't in the Clipper account's CSV, and
-- Clipper shows them only to someone who types in the card's number, expiry
-- and security code, which ClipperTV never asks for or keeps. So riders
-- download the history themselves and upload it.
--
-- A bank card is a clipper_cards row with kind 'bank'. Clipper gives it no
-- account number and the CSV names no card, so its account_number is a
-- made-up 'bank-...' id; card_name is whatever the rider calls it.
ALTER TABLE clipper_cards ADD COLUMN kind TEXT NOT NULL DEFAULT 'clipper';

-- When the rider last uploaded a history for the card (UTC), even one with
-- no rides in it: the monthly reminder counts from here.
ALTER TABLE clipper_cards ADD COLUMN uploaded_at TEXT;

-- Clipper's bank-card trip history CSV, one row per TRIP ID per user, as
-- delivered: END DATE/TIME, FARE, OPERATOR, START DATE/TIME, TRIP ID. No
-- locations, no card number. user_id is who uploaded it and account_number
-- the bank card they filed it under. Keyed per user, because an upload is
-- only the uploader's word: a made-up file can never hide or take another
-- rider's trips, only add to the uploader's own dashboard.
CREATE TABLE IF NOT EXISTS raw_bankcard (
    user_id         TEXT NOT NULL,
    trip_id         TEXT NOT NULL,
    account_number  TEXT NOT NULL,
    start_datetime  TEXT NOT NULL,
    end_datetime    TEXT,
    fare            REAL,
    operator        TEXT,
    first_seen      TEXT NOT NULL DEFAULT (datetime('now')),
    last_seen       TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, trip_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS raw_bankcard_account_idx
    ON raw_bankcard(account_number, start_datetime);

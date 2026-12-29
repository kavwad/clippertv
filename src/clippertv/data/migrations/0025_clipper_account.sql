-- What a rider's Clipper account shows besides rides.

-- How many cards it lists, NULL until its page has been read.
ALTER TABLE users ADD COLUMN clipper_card_count INTEGER;
-- When its order history was last read (UTC), NULL means never.
ALTER TABLE users ADD COLUMN orders_fetched_at TEXT;
-- Clipper's name for the fares a card gets ('Adult', 'Senior'), NULL if unread.
ALTER TABLE clipper_cards ADD COLUMN card_type TEXT;

-- Clipper's order history CSV: passes and cash bought, and fares refunded. As
-- delivered, but for PAYMENT and PAYMENT #: they describe the rider's bank
-- card, which we have no use for.
CREATE TABLE raw_orders (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_number  TEXT NOT NULL,
    order_number    TEXT NOT NULL,
    ordered_at      TEXT NOT NULL,             -- local time, ISO
    order_type      TEXT NOT NULL DEFAULT '',  -- 'Autoload', 'Sale'
    products        TEXT NOT NULL DEFAULT '',  -- 'Cash Value', several split by semicolons
    order_status    TEXT NOT NULL DEFAULT '',
    amount          REAL,                      -- NULL where Clipper says N/A
    first_seen      TEXT NOT NULL,
    last_changed    TEXT NOT NULL
);

CREATE UNIQUE INDEX raw_orders_row_idx
    ON raw_orders(account_number, order_number, ordered_at, order_type, products);

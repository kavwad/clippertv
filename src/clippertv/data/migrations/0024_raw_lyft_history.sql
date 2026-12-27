-- A rider's Lyft Bike ride history (account.lyftbikes.com/ride-history), as the
-- page shows it. It has what the data download leaves out, the price, but no
-- places. Only a ride with no receipt is priced from here.
CREATE TABLE raw_lyft_history (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      TEXT NOT NULL,
    day          TEXT NOT NULL,             -- 'December 16, 2026'
    start_time   TEXT NOT NULL,             -- '6:03 PM', Pacific
    duration     TEXT NOT NULL,             -- '18 min' or '3 min, 25 sec'
    price        TEXT NOT NULL,             -- '$3.32'
    bike         TEXT NOT NULL DEFAULT '',  -- '774-4675'
    imported_at  TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX raw_lyft_history_row_idx
    ON raw_lyft_history(user_id, day, start_time, bike);

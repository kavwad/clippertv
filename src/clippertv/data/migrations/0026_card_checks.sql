-- Which days of each card's history Clipper has answered for, as ranges that
-- don't overlap. A day in no range has never been asked for.
CREATE TABLE card_checks (
    account_number  TEXT NOT NULL,
    start_date      TEXT NOT NULL,
    end_date        TEXT NOT NULL,             -- inclusive
    -- 0: this card's rides came back. Otherwise, how many times none did; it's
    -- asked for again later until there have been enough (card_checks.py).
    blanks          INTEGER NOT NULL,
    last_blank      TEXT,                      -- when, while it is still to be asked for
    PRIMARY KEY (account_number, start_date)
);

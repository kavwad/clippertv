-- Which days of each card's history Clipper has answered for, as ranges that
-- don't overlap. A day in no range has never been asked for.
CREATE TABLE card_checks (
    account_number  TEXT NOT NULL,
    start_date      TEXT NOT NULL,
    end_date        TEXT NOT NULL,             -- inclusive
    -- 0: rides came back. 1: nothing did, so it's asked for once more on a
    -- later day. 2: nothing twice, taken as no rides.
    blanks          INTEGER NOT NULL,
    last_blank      TEXT,                      -- when, while blanks is 1
    PRIMARY KEY (account_number, start_date)
);

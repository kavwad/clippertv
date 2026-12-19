-- When the import last fetched this user's ride history from Clipper (UTC),
-- so the dashboard can say how fresh the data is even on a day with no rides,
-- and the next run knows how far back it has to reach to fill a gap.
ALTER TABLE users ADD COLUMN last_fetched_at TEXT;

-- Fetches that failed in a row. One bad day is Clipper's; needs_reauth is
-- set only once Clipper has turned the login away several days running.
ALTER TABLE users ADD COLUMN fetch_failures INTEGER NOT NULL DEFAULT 0;

-- Start from the last time the monthly import saw any of the user's rides.
UPDATE users SET last_fetched_at = (
    SELECT MAX(r.last_seen)
    FROM raw_csv r JOIN clipper_cards c ON c.account_number = r.account_number
    WHERE c.user_id = users.id
)
WHERE credentials_encrypted IS NOT NULL;

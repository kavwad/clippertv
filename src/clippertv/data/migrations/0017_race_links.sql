-- A rider's personal race link: <APP_URL>/race/<handle>, chosen in Settings.
ALTER TABLE users ADD COLUMN handle TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS users_handle_idx ON users(handle);

-- The link an ask to race came through. Whoever asked that way never learned
-- the other rider's email, so it isn't shown to them.
ALTER TABLE comparison_shares ADD COLUMN via_handle TEXT;

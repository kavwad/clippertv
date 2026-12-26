-- When a rider entered a working Clipper password again and a fetch of the days
-- they missed was started (UTC). Cleared once those rides are in.
ALTER TABLE users ADD COLUMN catch_up_at TEXT;

-- Whether the rider who asked to race has seen that the other one accepted.
ALTER TABLE comparison_shares ADD COLUMN told INTEGER NOT NULL DEFAULT 0;

-- Races already under way are no news.
UPDATE comparison_shares SET told = 1 WHERE status = 'accepted';

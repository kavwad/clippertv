-- What the dashboard's news strip may tell a rider (analytics/news.py).

-- Rides after this day (UTC) can be news. Set when the first import finishes,
-- so the history it brings in never is.
ALTER TABLE users ADD COLUMN news_from TEXT;

-- Riders whose history is already in: everything since they joined.
UPDATE users SET news_from = DATE(created_at) WHERE last_fetched_at IS NOT NULL;

-- Keys of the news the rider has dismissed, a JSON list, oldest first.
ALTER TABLE users ADD COLUMN news_seen TEXT;

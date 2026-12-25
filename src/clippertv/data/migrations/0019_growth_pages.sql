-- Growth limits that have paged, so each one pages once (scheduler/growth.py).
CREATE TABLE IF NOT EXISTS growth_pages (
    name     TEXT PRIMARY KEY,
    paged_at TEXT NOT NULL,
    value    REAL NOT NULL
);

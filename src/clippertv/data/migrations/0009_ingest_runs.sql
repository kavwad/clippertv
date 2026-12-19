-- One row per ingest run, so a run (scheduled or by hand) can be found and
-- read after the scheduler's own logs expire. detail is a JSON list with one
-- entry per account: user id, rows seen and new, newest ride per card, error.
CREATE TABLE IF NOT EXISTS ingest_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    trigger     TEXT NOT NULL,
    status      TEXT NOT NULL,
    accounts    INTEGER,
    new_rows    INTEGER,
    failures    INTEGER,
    detail      TEXT
);

CREATE INDEX IF NOT EXISTS ingest_runs_started_idx ON ingest_runs(started_at);

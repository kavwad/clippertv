-- Each rider's own address for forwarded receipts: <token>@tap.clippertv.app.
-- Mail to it reaches the app through a Cloudflare Email Worker (workers/tap-email).
CREATE TABLE IF NOT EXISTS tap_addresses (
    user_id          TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    token            TEXT NOT NULL UNIQUE,
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    -- Gmail's forwarding confirmation code, shown in Settings until used.
    confirm_code     TEXT,
    confirm_from     TEXT,
    confirm_at       TEXT,
    last_receipt_at  TEXT
);

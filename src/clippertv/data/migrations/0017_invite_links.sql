-- Friend invite links: <APP_URL>/invite/<token>. Each works for one person,
-- until expires_at (UTC). A used row stays, so reopening the link still says
-- who it linked you with.
CREATE TABLE IF NOT EXISTS invite_links (
    id                TEXT PRIMARY KEY,
    token             TEXT NOT NULL UNIQUE,
    inviter_user_id   TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at        TEXT NOT NULL,
    expires_at        TEXT NOT NULL,
    accepted_user_id  TEXT REFERENCES users(id) ON DELETE CASCADE,
    accepted_at       TEXT
);

CREATE INDEX IF NOT EXISTS invite_links_inviter_idx ON invite_links(inviter_user_id);

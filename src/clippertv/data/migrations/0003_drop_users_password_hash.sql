-- Sign-in moved to Cloudflare Access, so users never have a password here.
-- The column was NOT NULL and filled with '' on every insert.
ALTER TABLE users DROP COLUMN password_hash;

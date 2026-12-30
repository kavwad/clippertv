-- The unguessable half of a race link: <APP_URL>/race/<handle>/<race_code>.
-- Whoever has it was sent it, so opening it can start a race; the handle
-- alone can be guessed, so that only asks.
ALTER TABLE users ADD COLUMN race_code TEXT;

UPDATE users SET race_code = lower(hex(randomblob(5))) WHERE handle IS NOT NULL;

-- Whether friends' friends can see this rider's first name and pick them to
-- race. NULL: not asked yet, so no.
ALTER TABLE users ADD COLUMN name_shown INTEGER;

-- How a share began: 'ask' (the owner sees the asker's email), 'link' (a race
-- link with its code) or 'pick' (from people they may know). The last two
-- show nobody's email.
ALTER TABLE comparison_shares ADD COLUMN kind TEXT NOT NULL DEFAULT 'ask';

-- Whether the link's owner has seen that someone joined through it.
ALTER TABLE comparison_shares ADD COLUMN owner_told INTEGER NOT NULL DEFAULT 1;

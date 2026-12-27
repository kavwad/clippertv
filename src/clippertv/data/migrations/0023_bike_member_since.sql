-- Lyft Bike rides with no receipt are priced at the member rate from this day
-- (YYYY-MM-DD) on, or never ('never'). NULL: the rider hasn't said otherwise,
-- so every ride is priced as a member's.
ALTER TABLE users ADD COLUMN bike_member_since TEXT;

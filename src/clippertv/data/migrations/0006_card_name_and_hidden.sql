-- A card's label names the card, not a rider (one person can have several
-- cards, and a card can be named "Work").
ALTER TABLE clipper_cards RENAME COLUMN rider_name TO card_name;

-- Removing a card hides it: its rides stay stored, the dashboard leaves them
-- out, and the monthly import doesn't bring it back as a new card.
ALTER TABLE clipper_cards ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0;

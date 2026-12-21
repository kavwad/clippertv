-- "Ferry" is now three operators: SF Bay Ferry, Golden Gate Ferry and
-- Treasure Island Ferry. A rider who picked "Ferry" in Settings keeps all
-- three. The derived tables get the new names at the next rebuild; raw tables
-- keep whatever their source said.
UPDATE users
SET display_categories = REPLACE(
    display_categories,
    '"Ferry"',
    '"SF Bay Ferry", "Golden Gate Ferry", "Treasure Island Ferry"'
)
WHERE display_categories LIKE '%"Ferry"%';

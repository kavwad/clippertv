-- "Historic Streetcar" is now "Muni Streetcar". The derived tables are
-- relabeled here so the dashboard is right before the next rebuild (which
-- writes the new name anyway), and riders' saved category picks keep the
-- streetcar's color. Raw tables keep whatever their source said.
UPDATE boardings SET mode = 'Muni Streetcar' WHERE mode = 'Historic Streetcar';
UPDATE purchases SET category = 'Muni Streetcar' WHERE category = 'Historic Streetcar';
UPDATE monthly_totals SET category = 'Muni Streetcar' WHERE category = 'Historic Streetcar';
UPDATE users
SET display_categories = REPLACE(display_categories, '"Historic Streetcar"', '"Muni Streetcar"')
WHERE display_categories LIKE '%"Historic Streetcar"%';

-- Published adult fares between stations, as dated snapshots: a fare is in
-- force from effective_from until its system's next snapshot. Reference data
-- shipped with the code (clippertv/stations/data/fares.csv), copied in by
-- every rebuild; never edit by hand.
CREATE TABLE IF NOT EXISTS fares (
    system          TEXT NOT NULL,
    effective_from  TEXT NOT NULL,  -- YYYY-MM-DD
    from_id         TEXT NOT NULL,
    to_id           TEXT NOT NULL,
    price           REAL NOT NULL,
    PRIMARY KEY (from_id, to_id, effective_from)
);

-- The published fare for a boarding's stations on its day; NULL when either
-- station is unknown or the day is before the first snapshot. Clipper's
-- charge can be lower (transfer credit, BART high-value-discount purse).
ALTER TABLE boardings ADD COLUMN list_fare REAL;

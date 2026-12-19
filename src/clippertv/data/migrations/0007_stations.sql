-- Stations with coordinates, and the distance between each pair one operator
-- serves. Reference data shipped with the code (clippertv/stations/data),
-- copied in by every rebuild; never edit by hand.
CREATE TABLE IF NOT EXISTS stations (
    station_id  TEXT PRIMARY KEY,   -- "bart:CIVC", "caltrain:palo_alto", ...
    system      TEXT NOT NULL,      -- BART, Caltrain, SF Bay Ferry, Bay Wheels ...
    name        TEXT NOT NULL,      -- the name in the operator's feed
    lat         REAL NOT NULL,
    lon         REAL NOT NULL,
    source_id   TEXT NOT NULL       -- GTFS stop id or GBFS station short name
);

-- One row per direction, so a boarding joins on (station_id, end_station_id).
-- route_km is the distance riding the system (GTFS shapes where the feed has
-- them); NULL when no service links the two, e.g. two ferry operators.
CREATE TABLE IF NOT EXISTS station_distances (
    from_id     TEXT NOT NULL,
    to_id       TEXT NOT NULL,
    straight_km REAL NOT NULL,
    route_km    REAL,
    PRIMARY KEY (from_id, to_id)
);

-- Where a boarding started and ended. NULL when Clipper doesn't say or the
-- operator has no stations here: Muni and buses record only the tap-on stop
-- (often just the line), so their distance is unknown.
ALTER TABLE boardings ADD COLUMN station_id TEXT;
ALTER TABLE boardings ADD COLUMN end_station_id TEXT;

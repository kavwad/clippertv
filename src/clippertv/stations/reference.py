"""The checked-in station files: ``data/stations.csv`` and ``data/distances.csv``.

``clippertv-stations refresh`` writes them; the rebuild reads them.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from pathlib import Path

from clippertv.stations.gtfs import Distance, Station

DATA_DIR = Path(__file__).parent / "data"
STATIONS_CSV = DATA_DIR / "stations.csv"
DISTANCES_CSV = DATA_DIR / "distances.csv"

_STATION_COLS = ("station_id", "system", "name", "lat", "lon", "source_id")
_DISTANCE_COLS = ("from_id", "to_id", "straight_km", "route_km")


def read_stations(path: Path = STATIONS_CSV) -> list[Station]:
    with path.open(newline="", encoding="utf-8") as f:
        return [
            Station(
                r["station_id"],
                r["system"],
                r["name"],
                float(r["lat"]),
                float(r["lon"]),
                r["source_id"],
            )
            for r in csv.DictReader(f)
        ]


def read_distances(path: Path = DISTANCES_CSV) -> list[Distance]:
    with path.open(newline="", encoding="utf-8") as f:
        return [
            Distance(
                r["from_id"],
                r["to_id"],
                float(r["straight_km"]),
                float(r["route_km"]) if r["route_km"] else None,
            )
            for r in csv.DictReader(f)
        ]


def write_stations(stations: Iterable[Station], path: Path = STATIONS_CSV) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(_STATION_COLS)
        for s in sorted(stations, key=lambda s: (s.system, s.station_id)):
            w.writerow((s.station_id, s.system, s.name, s.lat, s.lon, s.source_id))


def write_distances(distances: Iterable[Distance], path: Path = DISTANCES_CSV) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(_DISTANCE_COLS)
        for d in sorted(distances, key=lambda d: (d.from_id, d.to_id)):
            route = "" if d.route_km is None else d.route_km
            w.writerow((d.from_id, d.to_id, d.straight_km, route))

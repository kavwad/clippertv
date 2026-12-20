"""The checked-in reference files: ``data/stations.csv``, ``data/distances.csv``
and ``data/fares.csv``.

``clippertv-stations refresh`` writes them; the rebuild reads them.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from clippertv.stations.gtfs import Distance, Station

DATA_DIR = Path(__file__).parent / "data"
STATIONS_CSV = DATA_DIR / "stations.csv"
DISTANCES_CSV = DATA_DIR / "distances.csv"

_STATION_COLS = ("station_id", "system", "name", "lat", "lon", "source_id", "active")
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
                r.get("active", "1") != "0",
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
            w.writerow(
                (
                    s.station_id,
                    s.system,
                    s.name,
                    s.lat,
                    s.lon,
                    s.source_id,
                    int(s.active),
                )
            )


def write_distances(distances: Iterable[Distance], path: Path = DISTANCES_CSV) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(_DISTANCE_COLS)
        for d in sorted(distances, key=lambda d: (d.from_id, d.to_id)):
            route = "" if d.route_km is None else d.route_km
            w.writerow((d.from_id, d.to_id, d.straight_km, route))


FARES_CSV = DATA_DIR / "fares.csv"
_FARE_COLS = ("system", "effective_from", "from_id", "to_id", "price")


@dataclass(frozen=True)
class ListFare:
    """A published adult fare, in force from ``effective_from`` (YYYY-MM-DD)
    until the same system's next snapshot."""

    system: str
    effective_from: str
    from_id: str
    to_id: str
    price: float


def read_list_fares(path: Path = FARES_CSV) -> list[ListFare]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return [
            ListFare(
                r["system"],
                r["effective_from"],
                r["from_id"],
                r["to_id"],
                float(r["price"]),
            )
            for r in csv.DictReader(f)
        ]


def write_list_fares(fares: Iterable[ListFare], path: Path = FARES_CSV) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(_FARE_COLS)
        for x in sorted(
            fares, key=lambda x: (x.system, x.effective_from, x.from_id, x.to_id)
        ):
            w.writerow(
                (x.system, x.effective_from, x.from_id, x.to_id, f"{x.price:.2f}")
            )

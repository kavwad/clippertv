"""Stations and distances from GTFS and GBFS feeds. Pure functions, no I/O.

A station is a GTFS parent station (or a stop with no parent), so the
platforms of one station share one point. Distances come from the feed's
own service:

- ``straight_km``: great-circle distance between the two stations.
- ``route_km``: shortest distance riding the system's trains or boats,
  station to station. Each hop between consecutive stops of a trip is
  measured along the trip's shape where the feed has one, else as a straight
  line (Golden Gate's ferries have no shapes). Changing trains at a station
  costs nothing, so a BART ride that transfers is measured the way it ran.
"""

from __future__ import annotations

import csv
import heapq
import io
import json
import math
import zipfile
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

EARTH_KM = 6371.0088


@dataclass(frozen=True)
class Station:
    station_id: str  # "<system prefix>:<id in its feed>", e.g. "bart:CIVC"
    system: str
    name: str
    lat: float
    lon: float
    source_id: str  # the stop or station id in the feed
    # False once its feed stops listing it: kept, so older rides keep their
    # station, but not counted in a system's total
    active: bool = True


@dataclass(frozen=True)
class Fare:
    """The adult fare for riding from one station to another, as published."""

    from_id: str
    to_id: str
    price: float


@dataclass(frozen=True)
class Distance:
    from_id: str
    to_id: str
    straight_km: float
    route_km: float | None


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_KM * math.asin(math.sqrt(a))


# A dockless bike left farther than this from a dock gets no station.
DOCK_RADIUS_KM = 0.15


def nearest(
    stations: Sequence[Station],
    lat: float,
    lon: float,
    max_km: float = DOCK_RADIUS_KM,
) -> Station | None:
    """The closest of stations within max_km of a point, if any."""
    best = min(
        stations, key=lambda s: haversine_km(lat, lon, s.lat, s.lon), default=None
    )
    if best is None or haversine_km(lat, lon, best.lat, best.lon) > max_km:
        return None
    return best


def _rows(zf: zipfile.ZipFile, name: str) -> Iterator[dict[str, str]]:
    if name not in zf.namelist():
        return iter(())
    text = io.TextIOWrapper(zf.open(name), encoding="utf-8-sig")
    return (
        {k.strip(): (v or "").strip() for k, v in r.items()}
        for r in csv.DictReader(text)
    )


class _Shape:
    """A polyline with the distance travelled at each point."""

    def __init__(self, points: list[tuple[float, float]]) -> None:
        self.points = points
        self.cum = [0.0]
        for (a, b), (c, d) in zip(points, points[1:], strict=False):
            self.cum.append(self.cum[-1] + haversine_km(a, b, c, d))

    def locate(self, lat: float, lon: float, start: int) -> tuple[float, int]:
        """(km along the shape, segment index) of the nearest point at or
        after segment ``start``, so stops are placed in trip order."""
        kx = 111.32 * math.cos(math.radians(lat))
        ky = 110.574
        best = (math.inf, self.cum[start], start)
        pts = self.points
        for i in range(start, len(pts) - 1):
            ax, ay = (pts[i][1] - lon) * kx, (pts[i][0] - lat) * ky
            bx, by = (pts[i + 1][1] - lon) * kx, (pts[i + 1][0] - lat) * ky
            dx, dy = bx - ax, by - ay
            seg2 = dx * dx + dy * dy
            t = 0.0 if seg2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / seg2))
            px, py = ax + t * dx, ay + t * dy
            d = px * px + py * py
            if d < best[0]:
                seg_km = self.cum[i + 1] - self.cum[i]
                best = (d, self.cum[i] + t * seg_km, i)
        return best[1], best[2]


class GtfsFeed:
    """The parts of one GTFS zip that stations, distances and fares need."""

    def __init__(self, zf: zipfile.ZipFile, route_types: Iterable[str]) -> None:
        self.zf = zf
        self.stops = {s["stop_id"]: s for s in _rows(zf, "stops.txt")}
        types = set(route_types)
        self.routes = {
            r["route_id"] for r in _rows(zf, "routes.txt") if r["route_type"] in types
        }
        trips = {
            t["trip_id"]: (t["route_id"], t.get("shape_id", ""))
            for t in _rows(zf, "trips.txt")
            if t["route_id"] in self.routes
        }
        calls: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for st in _rows(zf, "stop_times.txt"):
            if st["trip_id"] in trips:
                calls[st["trip_id"]].append((int(st["stop_sequence"]), st["stop_id"]))
        # (route_id, shape_id, stop ids in order), once per distinct trip shape
        self.patterns = sorted(
            {
                (*trips[trip], tuple(stop for _, stop in sorted(seq)))
                for trip, seq in calls.items()
            }
        )

    def station_of(self, stop_id: str) -> str:
        seen = set()
        while self.stops.get(stop_id, {}).get("parent_station") and (
            stop_id not in seen
        ):
            seen.add(stop_id)
            stop_id = self.stops[stop_id]["parent_station"]
        return stop_id

    def point(self, stop_id: str) -> tuple[float, float]:
        s = self.stops[stop_id]
        return float(s["stop_lat"]), float(s["stop_lon"])

    def feed_start(self) -> str | None:
        """The feed's first service date, as YYYY-MM-DD."""
        info = next(_rows(self.zf, "feed_info.txt"), {})
        day = info.get("feed_start_date") or min(
            (c["start_date"] for c in _rows(self.zf, "calendar.txt")), default=""
        )
        return f"{day[:4]}-{day[4:6]}-{day[6:8]}" if len(day) == 8 else None


def read_gtfs(
    zf: zipfile.ZipFile | GtfsFeed,
    *,
    prefix: str,
    system: str,
    route_types: Iterable[str] = (),
) -> tuple[list[Station], dict[tuple[str, str], float]]:
    """Stations served by ``route_types`` and the hop lengths between them.

    Hops are keyed (from_id, to_id) with the shorter id first, in km.
    """
    feed = zf if isinstance(zf, GtfsFeed) else GtfsFeed(zf, route_types)
    stops, station_of, point = feed.stops, feed.station_of, feed.point

    wanted = {shape for _, shape, _ in feed.patterns if shape}
    shape_pts: dict[str, list[tuple[int, float, float]]] = defaultdict(list)
    for p in _rows(feed.zf, "shapes.txt"):
        if p["shape_id"] in wanted:
            shape_pts[p["shape_id"]].append(
                (
                    int(p["shape_pt_sequence"]),
                    float(p["shape_pt_lat"]),
                    float(p["shape_pt_lon"]),
                )
            )
    shapes = {
        sid: _Shape([(lat, lon) for _, lat, lon in sorted(pts)])
        for sid, pts in shape_pts.items()
        if len(pts) > 1
    }

    # Per hop, the shortest length measured along a shape; a straight line
    # only where no trip over that hop has a usable shape.
    along_shape: dict[tuple[str, str], float] = {}
    straight: dict[tuple[str, str], float] = {}
    served: set[str] = set()
    for _, shape_id, seq in feed.patterns:
        shape = shapes.get(shape_id)
        along: list[float | None] = []
        idx = 0
        for stop in seq:
            if shape is None:
                along.append(None)
                continue
            km, idx = shape.locate(*point(stop), idx)
            along.append(km)
        for k in range(len(seq) - 1):
            a, b = station_of(seq[k]), station_of(seq[k + 1])
            served.update((a, b))
            if a == b:
                continue
            key = (a, b) if a < b else (b, a)
            line = haversine_km(*point(a), *point(b))
            straight[key] = line
            km_a, km_b = along[k], along[k + 1]
            # A shape that doesn't run the trip's way (or doubles back) can
            # place stops out of order; such a measure is thrown away.
            # Stops sit a little off their station's point, so a measure a bit
            # under the straight line is kept, raised to it.
            if km_a is not None and km_b is not None and km_b - km_a >= 0.9 * line:
                km = max(line, km_b - km_a)
                along_shape[key] = min(km, along_shape.get(key, math.inf))
    hops = {key: along_shape.get(key, line) for key, line in straight.items()}

    stations = [
        Station(f"{prefix}:{sid}", system, stops[sid]["stop_name"], *point(sid), sid)
        for sid in sorted(served)
    ]
    return stations, {
        (f"{prefix}:{a}", f"{prefix}:{b}"): km for (a, b), km in hops.items()
    }


def read_fares(feed: GtfsFeed, *, prefix: str) -> list[Fare]:
    """Adult fares between every two stations (and a station and itself).

    GTFS fares v1: a rule applies when each of its route, origin zone and
    destination zone is blank or matches the ride. A route rule needs one
    route that calls at both stations in that order. Where several fares
    apply, the cheapest is the one a rider pays. Rules with contains_id are
    ignored (none of the Bay Area feeds used here have them).
    """
    attrs = {
        a["fare_id"]: float(a["price"]) for a in _rows(feed.zf, "fare_attributes.txt")
    }
    rules = [
        (
            r["fare_id"],
            r.get("route_id", ""),
            r.get("origin_id", ""),
            r.get("destination_id", ""),
        )
        for r in _rows(feed.zf, "fare_rules.txt")
        if not r.get("contains_id") and r["fare_id"] in attrs
    ]
    if not rules:
        return []

    zones: dict[str, str] = {}
    for stop_id, stop in feed.stops.items():
        station = feed.station_of(stop_id)
        if stop.get("zone_id") and (station == stop_id or station not in zones):
            zones[station] = stop["zone_id"]

    rides: dict[tuple[str, str], set[str]] = defaultdict(set)
    served: set[str] = set()
    for route, _, seq in feed.patterns:
        stations = [feed.station_of(s) for s in seq]
        served.update(stations)
        for i, a in enumerate(stations):
            for b in stations[i:]:
                rides[(a, b)].add(route)

    out = []
    for a in sorted(served):
        for b in sorted(served):
            routes = rides.get((a, b), set())
            za, zb = zones.get(a, ""), zones.get(b, "")
            prices = [
                attrs[fare]
                for fare, route, origin, dest in rules
                if (not route or route in routes)
                and (not origin or origin == za)
                and (not dest or dest == zb)
            ]
            if prices:
                out.append(Fare(f"{prefix}:{a}", f"{prefix}:{b}", min(prices)))
    return out


def read_gbfs(data: bytes, *, prefix: str, system: str) -> list[Station]:
    """Docked bike-share stations from a GBFS station_information.json."""
    doc = json.loads(data)
    return sorted(
        (
            Station(
                f"{prefix}:{s['station_id']}",
                system,
                s["name"].strip(),
                round(float(s["lat"]), 6),
                round(float(s["lon"]), 6),
                s.get("short_name") or s["station_id"],
            )
            for s in doc["data"]["stations"]
        ),
        key=lambda s: s.station_id,
    )


def distances(
    stations: Iterable[Station], hops: dict[tuple[str, str], float]
) -> list[Distance]:
    """Every pair of the given stations (from_id <= to_id), by Dijkstra.

    A station is paired with itself at 0 km: Clipper records a tap out at the
    station you entered as a ride of no distance.
    """
    by_id = {s.station_id: s for s in stations}
    graph: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for (a, b), km in hops.items():
        graph[a].append((b, km))
        graph[b].append((a, km))
    out = []
    ids = sorted(by_id)
    for i, a in enumerate(ids):
        best = {a: 0.0}
        heap = [(0.0, a)]
        while heap:
            d, u = heapq.heappop(heap)
            if d > best[u]:
                continue
            for v, km in graph[u]:
                if d + km < best.get(v, math.inf):
                    best[v] = d + km
                    heapq.heappush(heap, (d + km, v))
        sa = by_id[a]
        for b in ids[i:]:
            sb = by_id[b]
            route = best.get(b)
            out.append(
                Distance(
                    a,
                    b,
                    round(haversine_km(sa.lat, sa.lon, sb.lat, sb.lon), 3),
                    None if route is None else round(route, 3),
                )
            )
    return out

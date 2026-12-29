"""The routes a rider takes, on every system, and how much of each they've seen.

A route is a bus or streetcar line ("Muni 7", "AC Transit 6") or, on systems
you tap on and off at (BART, Caltrain, ferries), a pair of stations taken in
either direction. Clipper names the line for most bus rides and both stations
for most train rides; rides without one count toward the total only.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache

from clippertv.derive.modes import (
    FERRIES,
    FERRY,
    LYFT_BIKE,
    NO_LINE,
    OPERATORS,
    STATION_SYSTEMS,
    line_name,
)
from clippertv.stations.lines import LineBadge, lines_between, lines_by_code
from clippertv.stations.reference import read_stations

YEARS_SHOWN = 3
# Station id prefixes per system, for counting stations seen out of all.
_STATION_PREFIXES = {
    "BART": ("bart:",),
    "Caltrain": ("caltrain:",),
    # "Your reach" counts the three ferry operators' terminals together.
    FERRY: ("sfbayferry:", "ggferry:", "tiferry:"),
    LYFT_BIKE: ("baywheels:",),
}
_UNITS = {FERRY: "terminals", LYFT_BIKE: "docks"}
# Systems whose routes are station pairs: trains, ferries, and bike-share
# docks (each bike ride's ends are snapped to the nearest dock).
PAIR_SYSTEMS = STATION_SYSTEMS | {LYFT_BIKE}
_SUFFIXES = (" Caltrain Station", " Station", " Ferry Terminal")
_SHORT = {
    "San Francisco International Airport": "SFO",
    "Oakland International Airport": "Oakland Airport",
}


@dataclass(frozen=True)
class RouteStat:
    system: str  # the operator: "Muni", "BART", "AC Transit"
    category: str  # the chart category it's drawn in (Muni's mode)
    code: str | None  # a line's number or letter; None for a station pair
    name: str  # "Haight/Noriega", "Civic Center ↔ 12th Street", or ""
    total: int
    first: datetime
    by_year: dict[str, int] = field(default_factory=dict)
    rides: dict[str, str] = field(default_factory=dict)  # rides feed filter
    # the lines stopping at both ends of a station pair
    lines: list[LineBadge] = field(default_factory=list)

    @property
    def label(self) -> str:
        return " ".join(p for p in (self.system, self.code, self.name) if p)


# Short names for the facts row, where the full one won't fit on a line.
SHORT_NAMES = {
    "Golden Gate Transit": "GGT",
    "Golden Gate Ferry": "GG Ferry",
    "Treasure Island Ferry": "TI Ferry",
    "County Connection": "County Conn.",
    "Sonoma County Transit": "Sonoma County",
    "Santa Rosa CityBus": "CityBus",
    "Tri Delta Transit": "Tri Delta",
    "Union City Transit": "Union City",
    "Petaluma Transit": "Petaluma",
    "Vacaville City Coach": "City Coach",
    "Dumbarton Express": "Dumbarton",
}


@dataclass(frozen=True)
class Collection:
    system: str
    unit: str  # "lines", "stations", "terminals"
    seen: int
    total: int | None  # None where we don't have the system's list
    rides: int = 0
    # Line codes or station ids: the ones ridden, and the rest that count.
    ridden: frozenset[str] = frozenset()
    left: frozenset[str] = frozenset()

    @property
    def label(self) -> str:
        return f"{SHORT_NAMES.get(self.system, self.system)} {self.unit}"


@dataclass(frozen=True)
class RouteSummary:
    routes: list[RouteStat]  # most ridden first
    years: list[str]  # the latest few years with a known route, oldest first
    known: int  # transit rides with a known route
    rides_total: int  # transit rides
    collections: list[Collection]  # most seen first
    newest: RouteStat  # first taken most recently (bike-share only if nothing else)
    new_routes: list[RouteStat]  # first taken in the latest year with rides
    latest_year: str
    systems: int  # operators ridden
    systems_total: int  # operators that take Clipper
    top_station: tuple[str, str, int] | None  # (system, name, rides in or out)
    top_station_id: str | None = None
    system_totals: list[tuple[str, int]] = field(default_factory=list)


@cache
def _active_stations() -> frozenset[str]:
    """Stations their feeds still list (retired ones stay in the file)."""
    return frozenset(s.station_id for s in read_stations() if s.active)


@cache
def _stations() -> dict[str, str]:
    """Station id -> short name: "Palo Alto", not "Palo Alto Station", and
    "Civic Center", not "Civic Center / UN Plaza"."""
    names = {}
    for s in read_stations():
        name = s.name
        for suffix in _SUFFIXES:
            name = name.removesuffix(suffix)
        name = name.split(" / ")[0]
        names[s.station_id] = _SHORT.get(name, name)
    return names


def station_name(station_id: str) -> str:
    return _stations().get(station_id, station_id.partition(":")[2])


def trip_name(a: str, b: str) -> str:
    return f"{station_name(a)} ↔ {station_name(b)}"


def route_key(op: str, route: str | None, start: str | None, end: str | None):
    """A route's identity, or None when the ride doesn't say."""
    if op in PAIR_SYSTEMS:
        if start and end and start != end:
            return (op, None, *sorted((start, end)))
        return None
    code = (route or "").strip().upper()
    if code in NO_LINE:
        return None
    if op == "Muni" and line_name(op, code) is None:
        return None  # Muni statements put station and fare codes here
    return (op, code)


def summarize(rows: Iterable[tuple]) -> RouteSummary | None:
    """Rows of (operator, mode, route, station, end station, month, rides,
    first ts) -> the rider's routes, or None when no ride has one."""
    rides_total = 0
    totals: dict[tuple, int] = {}
    firsts: dict[tuple, str] = {}
    years: dict[tuple, dict[str, int]] = {}
    modes: dict[tuple, dict[str, int]] = {}
    stations: dict[str, set[str]] = {}
    at_station: dict[tuple[str, str], int] = {}
    systems: set[str] = set()
    system_rides: dict[str, int] = {}
    for op, mode, route, start, end, month, rides, first in rows:
        if op != LYFT_BIKE:
            rides_total += rides
        systems.add(op)
        system_rides[op] = system_rides.get(op, 0) + rides
        for sid in (start, end):
            if sid:
                stations.setdefault(op, set()).add(sid)
                if op in STATION_SYSTEMS:
                    key = (op, sid)
                    at_station[key] = at_station.get(key, 0) + rides
        key = route_key(op, route, start, end)
        if key is None:
            continue
        totals[key] = totals.get(key, 0) + rides
        firsts[key] = min(firsts.get(key, first), first)
        by_year = years.setdefault(key, {})
        by_year[month[:4]] = by_year.get(month[:4], 0) + rides
        by_mode = modes.setdefault(key, {})
        by_mode[mode] = by_mode.get(mode, 0) + rides
    if not totals:
        return None
    latest = max(y for by_year in years.values() for y in by_year)
    routes = sorted(
        (
            _stat(key, totals[key], firsts[key], years[key], modes[key])
            for key in totals
        ),
        key=lambda s: (-s.total, s.first),
    )
    top_st = _top_station(at_station)
    return RouteSummary(
        routes=routes,
        years=sorted({y for s in routes for y in s.by_year})[-YEARS_SHOWN:],
        known=sum(n for key, n in totals.items() if key[0] != LYFT_BIKE),
        rides_total=rides_total,
        collections=_collections(
            totals,
            _stations_by_reach(stations),
            system_rides=_rides_by_reach(system_rides),
        ),
        newest=max(_steady(routes), key=lambda s: s.first),
        new_routes=[s for s in _steady(routes) if str(s.first.year) == latest],
        latest_year=latest,
        systems=len({reach_system(op) for op in systems} & _CLIPPER_SYSTEMS),
        systems_total=len(_CLIPPER_SYSTEMS),
        top_station=top_st[:3] if top_st else None,
        top_station_id=top_st[3] if top_st else None,
        system_totals=sorted(system_rides.items(), key=lambda kv: (-kv[1], kv[0])),
    )


def reach_system(op: str) -> str:
    """The system an operator counts as in "Your reach": the three ferry
    operators are one there, and themselves everywhere else."""
    return FERRY if op in FERRIES else op


def _stations_by_reach(stations: dict[str, set[str]]) -> dict[str, set[str]]:
    """Stations seen per operator, with the ferries' merged."""
    out: dict[str, set[str]] = {}
    for op, seen in stations.items():
        out.setdefault(reach_system(op), set()).update(seen)
    return out


def _rides_by_reach(rides: dict[str, int]) -> dict[str, int]:
    """Rides per operator, with the ferries' added together."""
    out: dict[str, int] = {}
    for op, n in rides.items():
        key = reach_system(op)
        out[key] = out.get(key, 0) + n
    return out


# Every operator that takes Clipper, one name each (the ferries are one).
_CLIPPER_SYSTEMS = {reach_system(op) for op in OPERATORS.values()}


def clipper_systems() -> set[str]:
    """Every system that takes Clipper, the ferries as one."""
    return set(_CLIPPER_SYSTEMS)


def _steady(routes: list[RouteStat]) -> list[RouteStat]:
    """The routes "Newest" and "New in" draw from. Bike-share dock pairs change
    from ride to ride, so they'd swamp both: they count only when the rider
    has nothing else."""
    return [s for s in routes if s.system != LYFT_BIKE] or routes


def _top_station(at_station: dict[tuple[str, str], int]):
    """The station tapped at most, in or out, on a train or ferry."""
    if not at_station:
        return None
    (op, sid), n = max(sorted(at_station.items()), key=lambda kv: kv[1])
    return op, station_name(sid), n, sid


def _stat(key: tuple, total: int, first: str, by_year, by_mode) -> RouteStat:
    category = max(sorted(by_mode), key=lambda m: by_mode[m])
    if key[1] is None:  # a station pair
        op, _, a, b = key
        return RouteStat(
            op,
            category,
            None,
            trip_name(a, b),
            total,
            datetime.fromisoformat(first),
            by_year,
            {"trip": f"{a}|{b}"},
            lines_between(a, b),
        )
    op, code = key
    return RouteStat(
        op,
        category,
        code,
        line_name(op, code) or "",
        total,
        datetime.fromisoformat(first),
        by_year,
        {"line": f"{op}:{code}"},
    )


@cache
def system_lines(op: str) -> tuple[frozenset[str], frozenset[str]]:
    """An operator's running line codes, and the ones that count toward its
    total (running, and not school trips or rail-replacement buses)."""
    mine = [ln for (o, _), ln in lines_by_code().items() if o == op]
    return (
        frozenset(ln.code for ln in mine if ln.active),
        frozenset(ln.code for ln in mine if ln.counted),
    )


def _collections(
    totals: dict,
    stations: dict[str, set[str]],
    *,
    system_rides: dict[str, int] | None = None,
) -> list[Collection]:
    """Lines seen on each bus system and stations on each train or ferry one,
    out of the system's own count where we have it."""
    counts = system_rides or {}
    out = []
    lines: dict[str, set[str]] = {}
    for key in totals:
        if key[1] is not None:
            lines.setdefault(key[0], set()).add(key[1])
    for op, codes in lines.items():
        running, counted = system_lines(op)
        # A ridden code the agency doesn't list still counts, as does a line
        # gone from its feed (the L, while buses stood in for it). School trips
        # and rail-replacement buses don't.
        seen = {c for c in codes if c not in running - counted}
        total = len(counted | seen) if counted else None
        out.append(
            Collection(
                op,
                "lines",
                len(seen),
                total,
                counts.get(op, 0),
                frozenset(seen),
                counted - seen,
            )
        )
    for system, prefixes in _STATION_PREFIXES.items():
        seen = stations.get(system, set())
        if not seen:
            continue
        known = {sid for sid in _stations() if sid.startswith(prefixes)}
        active = {sid for sid in known if sid in _active_stations()}
        mine = seen & known
        # A retired station the rider used still counts, as with bus lines.
        out.append(
            Collection(
                system,
                _UNITS.get(system, "stations"),
                len(mine),
                len(active | mine),
                counts.get(system, 0),
                frozenset(mine),
                frozenset(active - mine),
            )
        )
    return sorted(
        out,
        key=lambda c: (
            -(c.seen / c.total) if c.total else 1.0,
            -c.seen,
            c.system,
        ),
    )


@dataclass(frozen=True)
class Place:
    """A line, station or system in "Your reach"."""

    code: str | None  # a line's number or letter
    name: str
    rides: dict[str, str]  # rides feed filter
    color: str | None = None  # a system's own
    opens: str | None = None  # the system whose lines or stations it opens


def places(c: Collection, ids: Iterable[str]) -> list[Place]:
    """Some of a collection's lines, in number order, or stations, by name."""
    if c.unit != "lines":
        found = [Place(None, station_name(i), {"station": i}) for i in ids]
        return sorted(found, key=lambda p: p.name.casefold())

    def order(code: str) -> tuple:
        digits = re.match(r"\d*", code)
        number = digits.group() if digits else ""
        return (not number, int(number or 0), code)

    return [
        Place(code, line_name(c.system, code) or "", {"line": f"{c.system}:{code}"})
        for code in sorted(ids, key=order)
    ]


def top_route(rows: Iterable[tuple], period: str) -> RouteStat | None:
    """The route taken most in a month (YYYY-MM), a year, or ever (""), excluding
    bike-share when transit routes exist."""
    month = [r for r in rows if r[5].startswith(period)]
    summary = summarize(month)
    return _steady(summary.routes)[0] if summary else None

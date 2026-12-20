"""The routes a rider takes, on every system, and how much of each they've seen.

A route is a bus or streetcar line ("Muni 7", "AC Transit 6") or, on systems
you tap in and out of (BART, Caltrain, ferries), a pair of stations taken in
either direction. Clipper names the line for most bus rides and both stations
for most train rides; rides without one count toward the total only.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache

from clippertv.derive.modes import (
    MUNI_LINES,
    NO_LINE,
    STATION_SYSTEMS,
    muni_line_name,
)
from clippertv.stations.reference import read_stations

# Not counted toward the Muni collection: buses that stand in for a rail line,
# and the E, which isn't running.
_NOT_COLLECTED = {"KBUS", "LBUS", "MBUS", "NBUS", "TBUS", "E"}
MUNI_COLLECTABLE = [code for code in MUNI_LINES if code not in _NOT_COLLECTED]
YEARS_SHOWN = 3
# Station id prefixes per system, for counting stations seen out of all.
_STATION_PREFIXES = {
    "BART": ("bart:",),
    "Caltrain": ("caltrain:",),
    "Ferry": ("sfbayferry:", "ggferry:", "tiferry:"),
}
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

    @property
    def label(self) -> str:
        return " ".join(p for p in (self.system, self.code, self.name) if p)


@dataclass(frozen=True)
class Collection:
    system: str
    unit: str  # "lines", "stations", "terminals"
    seen: int
    total: int
    missing: list[tuple[str, str]]  # (code or "", name)


@dataclass(frozen=True)
class RouteSummary:
    routes: list[RouteStat]  # most ridden first
    years: list[str]  # the latest few years with a known route, oldest first
    known: int  # rides with a known route
    rides_total: int
    collections: list[Collection]
    newest: RouteStat  # first taken most recently
    rarest: RouteStat  # fewest rides; the more recent first ride on a tie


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


def _key(op: str, route: str | None, start: str | None, end: str | None):
    """A route's identity, or None when the ride doesn't say."""
    if op in STATION_SYSTEMS:
        if start and end and start != end:
            return (op, None, *sorted((start, end)))
        return None
    code = (route or "").strip().upper()
    if code in NO_LINE:
        return None
    if op == "Muni" and muni_line_name(code) is None:
        return None  # station codes and fare codes in old statements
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
    for op, mode, route, start, end, month, rides, first in rows:
        rides_total += rides
        for sid in (start, end):
            if sid:
                stations.setdefault(op, set()).add(sid)
        key = _key(op, route, start, end)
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
    routes = sorted(
        (
            _stat(key, totals[key], firsts[key], years[key], modes[key])
            for key in totals
        ),
        key=lambda s: (-s.total, s.first),
    )
    return RouteSummary(
        routes=routes,
        years=sorted({y for s in routes for y in s.by_year})[-YEARS_SHOWN:],
        known=sum(totals.values()),
        rides_total=rides_total,
        collections=_collections(totals, stations),
        newest=max(routes, key=lambda s: s.first),
        rarest=min(routes, key=lambda s: (s.total, -s.first.timestamp())),
    )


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
        )
    op, code = key
    return RouteStat(
        op,
        category,
        code,
        (muni_line_name(code) or "") if op == "Muni" else "",
        total,
        datetime.fromisoformat(first),
        by_year,
        {"line": f"{op}:{code}"},
    )


def _collections(totals: dict, stations: dict[str, set[str]]) -> list[Collection]:
    out = []
    muni = {key[1] for key in totals if key[0] == "Muni"}
    if muni:
        out.append(
            Collection(
                "Muni",
                "lines",
                sum(c in muni for c in MUNI_COLLECTABLE),
                len(MUNI_COLLECTABLE),
                [(c, MUNI_LINES[c]) for c in MUNI_COLLECTABLE if c not in muni],
            )
        )
    for system, prefixes in _STATION_PREFIXES.items():
        seen = stations.get(system, set())
        if not seen:
            continue
        every = sorted(
            (sid for sid in _stations() if sid.startswith(prefixes)),
            key=station_name,
        )
        out.append(
            Collection(
                system,
                "terminals" if system == "Ferry" else "stations",
                sum(sid in seen for sid in every),
                len(every),
                [("", station_name(sid)) for sid in every if sid not in seen],
            )
        )
    return out


def top_route(rows: Iterable[tuple], period: str) -> RouteStat | None:
    """The route taken most in a month (YYYY-MM)."""
    month = [r for r in rows if r[5] == period]
    summary = summarize(month)
    return summary.routes[0] if summary else None

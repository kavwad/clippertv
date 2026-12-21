"""Clipper's location strings -> station ids.

Each source spells a station its own way: the statement PDFs say
"Civic Center (BART)", the CSV "Civic Center", the feed
"Civic Center / UN Plaza". A string is matched in this order:

1. ``ALIASES``, by the boarding's operator (as ``derive.modes`` names it).
2. The one station of that operator's systems whose name is the same once
   both are normalized (case, "(BART)", "Station", "Street" -> "St", ...).
   A name that fits two stations is left unmatched rather than guessed.

Muni, AC Transit and other buses aren't here: Clipper records only where the
rider tapped on (often just the line's name), so their distance is unknown.

Golden Gate ferries charge one fare per route and print no exit, but the
statement's route code ("L-SF") names both ends, so the end comes from it.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable

from clippertv.stations.gtfs import Station

# Boarding operator -> the station systems its locations can be in.
SYSTEMS: dict[str, tuple[str, ...]] = {
    "BART": ("BART",),
    "Caltrain": ("Caltrain",),
    "SF Bay Ferry": ("SF Bay Ferry",),
    "Golden Gate Ferry": ("Golden Gate Ferry",),
    # The island's boat docks at SF Bay Ferry's Ferry Building terminal.
    "Treasure Island Ferry": ("Treasure Island Ferry", "SF Bay Ferry"),
    "Lyft Bike": ("Bay Wheels",),
}

ALIASES: dict[str, dict[str, str]] = {
    "BART": {
        "12th Street / Oakland City Cen": "bart:12TH",
        "Oakland City Center 12th St": "bart:12TH",
        "Oakland City Center 12th St (BART)": "bart:12TH",
        "Civic Center": "bart:CIVC",
        "Civic Center (BART)": "bart:CIVC",
        "Montgomery": "bart:MONT",
        "Montgomery (BART)": "bart:MONT",
        "Powell": "bart:POWL",
        "OAC Coliseum": "bart:COLS",
        "SFO Airport": "bart:SFIA",
        "San Francisco Airport": "bart:SFIA",
    },
    "Caltrain": {
        "4th and King (Caltrain)": "caltrain:san_francisco",
        "4th and King": "caltrain:san_francisco",
    },
    "SF Bay Ferry": {
        "Ferry Building /Downtown SF": "sfbayferry:7201",
        "Ferry Building/Downtown SF": "sfbayferry:7201",
        "San Francisco Ferry Building": "sfbayferry:7201",
        "Alameda-Main St.": "sfbayferry:7208",
        "Main Street Alameda Ferry Term": "sfbayferry:7208",
        "Seaplane Lagoon": "sfbayferry:7207",
        "Harbor Bay": "sfbayferry:7206",
        "Oakland": "sfbayferry:7209",
        "Richmond": "sfbayferry:7211",
        "Vallejo": "sfbayferry:7212",
        "Mare Island": "sfbayferry:7213",
        "South San Francisco": "sfbayferry:7205",
    },
    "Treasure Island Ferry": {
        "Ferry Building /Downtown SF": "sfbayferry:7201",
        "Ferry Building/Downtown SF": "sfbayferry:7201",
        "San Francisco Ferry Building": "sfbayferry:7201",
        "Treasure Island": "tiferry:terminal",
    },
    "Golden Gate Ferry": {
        "SF Ferry (GGF)": "ggferry:SFFT",
        "San Francisco Ferry Dock": "ggferry:SFFT",
        "Larkspur (GGF)": "ggferry:LFT",
        "Larkspur Ferry Dock": "ggferry:LFT",
        "Angel Island (GGF)": "ggferry:AIFT",
        "Angel Island": "ggferry:AIFT",
        "Sausalito (GGF)": "ggferry:SFT",
        "Tiburon (GGF)": "ggferry:TFT",
    },
}

# Golden Gate Ferry route codes ("L-SF" = Larkspur to San Francisco).
GG_ROUTE_ENDS = {
    "SF": "ggferry:SFFT",
    "L": "ggferry:LFT",
    "A": "ggferry:AIFT",
    "S": "ggferry:SFT",
    "T": "ggferry:TFT",
}
_ROUTE_CODE = re.compile(r"^([A-Z]+)-([A-Z]+)$")

_DROP = re.compile(r"\((bart|caltrain|ggf|muni)\)|\bstation\b|\bcaltrain\b")
_WORDS = {"street": "st", "avenue": "ave", "&": "and"}


def normalize(name: str) -> str:
    text = _DROP.sub(" ", name.lower())
    text = re.sub(r"[^a-z0-9& ]+", " ", text)
    return " ".join(_WORDS.get(w, w) for w in text.split())


class Resolver:
    """Look up stations for boardings, using one set of stations."""

    def __init__(self, stations: Iterable[Station]) -> None:
        self.ids = set()
        self._by_name: dict[tuple[str, str], set[str]] = defaultdict(set)
        for s in stations:
            self.ids.add(s.station_id)
            self._by_name[(s.system, normalize(s.name))].add(s.station_id)

    def station(self, operator: str, location: str | None) -> str | None:
        location = (location or "").strip()
        if not location or operator not in SYSTEMS:
            return None
        alias = ALIASES.get(operator, {}).get(location)
        if alias is not None:
            return alias if alias in self.ids else None
        key = normalize(location)
        found = set().union(
            *(self._by_name.get((system, key), set()) for system in SYSTEMS[operator])
        )
        return found.pop() if len(found) == 1 else None

    def pair(
        self,
        operator: str,
        location: str | None,
        end_location: str | None,
        route: str | None = None,
    ) -> tuple[str | None, str | None]:
        """(start station, end station) of a boarding; None where unknown."""
        start = self.station(operator, location)
        end = self.station(operator, end_location)
        if end is None and operator == "Golden Gate Ferry":
            m = _ROUTE_CODE.match((route or "").strip().upper())
            if m and GG_ROUTE_ENDS.get(m.group(1)) == start:
                end = GG_ROUTE_ENDS.get(m.group(2))
        return start, end

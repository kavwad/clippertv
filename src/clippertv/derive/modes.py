"""Operator and mode names, decided in code so they can be tested.

Clipper names an operator differently in each source ("SF Muni" in statements,
"Muni" in the CSV, "WETA" for SF Bay Ferry), and Muni rows say little about the
vehicle: statements carry a route code, the CSV a line name or nothing useful.
"""

from __future__ import annotations

import re

from clippertv.stations.lines import lines_by_code

SF_BAY_FERRY = "SF Bay Ferry"
GG_FERRY = "Golden Gate Ferry"
TI_FERRY = "Treasure Island Ferry"
FERRIES = (SF_BAY_FERRY, GG_FERRY, TI_FERRY)
FERRY = "Ferry"  # the three together, where they're counted as one

OPERATORS = {
    "SF Muni": "Muni",
    "Muni": "Muni",
    "SFMTA": "Muni",  # its agency, on a rare CSV row
    "Muni Bus": "Muni",
    "Muni Metro": "Muni",
    "Cable Car": "Muni",
    "BART": "BART",
    "Caltrain": "Caltrain",
    # Three ferry operators, each its own system: SF Bay Ferry (run by WETA,
    # the name Clipper gives it), Golden Gate Ferry (Larkspur, Sausalito,
    # Tiburon, Angel Island) and the Treasure Island ferry.
    "WETA": SF_BAY_FERRY,
    "San Francisco Bay Ferry": SF_BAY_FERRY,
    "SF Bay Ferry": SF_BAY_FERRY,
    "Golden Gate Ferry": GG_FERRY,
    "Treasure Island Ferry": TI_FERRY,
    "AC Transit": "AC Transit",
    "SamTrans": "SamTrans",
    "Golden Gate Transit": "Golden Gate Transit",
    "VTA": "VTA",
    "Marin Transit": "Marin Transit",
    # Other Clipper agencies, named ahead of anyone riding them. The CSV's
    # exact strings for these are guesses (statements and the CSV agree on
    # every name seen so far except Muni's): the ingest reports any operator
    # it has never stored before, so a wrong guess shows up and can be fixed.
    "County Connection": "County Connection",
    "CCCTA": "County Connection",
    "Tri Delta Transit": "Tri Delta Transit",
    "Tri Delta": "Tri Delta Transit",
    "WestCAT": "WestCAT",
    "SolTrans": "SolTrans",
    "FAST": "FAST",
    "Fairfield and Suisun Transit": "FAST",
    "VINE": "VINE",
    "Napa VINE": "VINE",
    "Napa Vine": "VINE",
    "SMART": "SMART",
    "Sonoma-Marin Area Rail Transit": "SMART",
    "Santa Rosa CityBus": "Santa Rosa CityBus",
    "Sonoma County Transit": "Sonoma County Transit",
    "Petaluma Transit": "Petaluma Transit",
    "Union City Transit": "Union City Transit",
    "Vacaville City Coach": "Vacaville City Coach",
    "City Coach": "Vacaville City Coach",
    "Wheels": "Wheels",
    "LAVTA": "Wheels",
    "Dumbarton Express": "Dumbarton Express",
}

LYFT_BIKE = "Lyft Bike"
MUNI_BUS = "Muni Bus"
MUNI_METRO = "Muni Metro"
STREETCAR = "Muni Streetcar"  # the F (and the E, when it runs)
CABLE_CAR = "Cable Car"

_METRO_LINES = {"J", "K", "L", "M", "N", "T", "S", "KT"}
_STREETCAR_LINES = {"F", "E"}
_CABLE_CAR_LINES = {"PH", "PM", "C", "CA"}
# Statement route codes for subway stations.
_SUBWAY_CODES = {"POW", "MON", "CIC", "EMB", "CAS", "VAN"}
_NO_ROUTE = {"", "MTANONE", "NONE", "NBUS"}
# Market Street subway stations. Balboa Park is not here: most taps there
# are on buses.
SUBWAY_STATIONS = {
    "Castro",
    "Church",
    "Forest Hill",
    "West Portal",
    "Van Ness",
    "Van Ness (Muni)",
    "Civic Center",
    "Civic Center (Muni)",
    "Powell",
    "Powell (Muni)",
    "Montgomery",
    "Montgomery (Muni)",
    "Embarcadero",
    "Embarcadero (Muni)",
    "Chinatown",
    "Union Square",
    "Union Square/Market St",
    "Yerba Buena/Moscone",
    "4th & Brannan",
}
# Line names come from data/lines.csv (agencies' GTFS, see stations/lines.py).
# Other spellings of a line's name, for matching only.
_LINE_ALIASES = {"Third": "T", "California Street Cable Car": "CA"}


def _line_key(name: str) -> str:
    """'Ashbury/18th Street' and 'ASHBURY-18TH ST' both -> 'ashbury 18th st'."""
    words = re.sub(r"[^a-z0-9']+", " ", name.lower()).split()
    short = {"street": "st", "avenue": "ave", "and": "&"}
    return " ".join(short.get(w, w) for w in words)


_LINES_BY_NAME = {
    _line_key(ln.name): code
    for (op, code), ln in lines_by_code().items()
    # "California Street" could be the 1 bus in the CSV, and "Embarcadero" is
    # the subway station, not the E line.
    if op == "Muni" and ln.name and code not in ("CA", "E")
} | {_line_key(name): code for name, code in _LINE_ALIASES.items()}
# Bus fares are under $4; a Muni tap of $5 or more is a cable car.
CABLE_CAR_MIN_FARE = 5.0

CALTRAIN_STATIONS = {
    "4th and King (Caltrain)",
    "22nd Street",
    "Bayshore",
    "South San Francisco",
    "San Bruno (Caltrain)",
    "Millbrae (Caltrain)",
    "Broadway",
    "Burlingame",
    "San Mateo",
    "Hayward Park",
    "Hillsdale",
    "Belmont",
    "San Carlos",
    "Redwood City",
    "Atherton",
    "Menlo Park",
    "Palo Alto",
    "California Ave",
    "San Antonio",
    "Mountain View",
    "Sunnyvale",
    "Lawrence",
    "Santa Clara",
    "College Park",
    "San Jose Diridon",
    "Tamien",
}


def operator(name: str | None) -> str:
    """One name per operator, whichever source it came from."""
    name = (name or "").strip()
    return OPERATORS.get(name, name or "Other")


def muni_mode(route: str | None, location: str | None, fare: float | None) -> str:
    """Bus, Metro, streetcar or cable car, from a route code, place and fare."""
    route = (route or "").strip().upper()
    if route.startswith("CC") or route in _CABLE_CAR_LINES:
        return CABLE_CAR
    if fare is not None and fare >= CABLE_CAR_MIN_FARE:
        return CABLE_CAR
    if route in _METRO_LINES or route in _SUBWAY_CODES:
        return MUNI_METRO
    if route in _STREETCAR_LINES:
        return STREETCAR
    if route not in _NO_ROUTE and not route.isalpha():
        return MUNI_BUS  # numbered routes: 7, 38R, 14R ...
    if (location or "").strip() in SUBWAY_STATIONS:
        return MUNI_METRO
    return MUNI_BUS


def mode(op: str, route: str | None, location: str | None, fare: float | None) -> str:
    """The dashboard category for a boarding: the operator, or Muni's mode."""
    return muni_mode(route, location, fare) if op == "Muni" else op


def csv_muni_route(start_location: str | None) -> str | None:
    """The line code behind a CSV Muni START LOCATION, when it names a line.

    Since Dec 2025 the CSV names the line ("Haight/Noriega"); before that it
    named the stop ("Ortega St & 48th Ave (15828)"), which matches nothing.
    """
    return _LINES_BY_NAME.get(_line_key(start_location or ""))


# Operators whose rides have two ends (tap on, tap off) and no line.
STATION_SYSTEMS = {"BART", "Caltrain", "SMART", *FERRIES}
# Route codes that name no line (statements' catch-alls).
NO_LINE = {"", "MTANONE", "NONE", "NBUS", "FERRY", "9999", "LOC", "LRV"}
# Codes Clipper files a line under that aren't the line's own name.
# Muni's come from its internal numbers: 59, 60 and 61 are the cable cars.
# AC Transit publishes no list, so its codes were read off the rides: 301 is
# tapped on the 1T's platforms, 105 and 106 charge the transbay fare to and from
# Berkeley, 151 leaves from Rockridge and Downtown Berkeley. One-letter lines sit
# at their letter's place (E is 105, F is 106), so 124 and 129 have longer names:
# 124 runs on weekends too, which leaves only the NL, and 129 is tapped at weekday
# rush hour, which fits the NX. Codes that could be more than one line (372, 51)
# stay as they come.
_LINE_CODES = {
    ("Muni", "CC59"): "PM",
    ("Muni", "CC60"): "PH",
    ("Muni", "CC61"): "CA",
    ("Muni", "15BH"): "15",
    ("AC Transit", "105"): "E",
    ("AC Transit", "106"): "F",
    ("AC Transit", "124"): "NL",
    ("AC Transit", "129"): "NX",
    ("AC Transit", "151"): "51B",
    ("AC Transit", "301"): "1T",
}
DUMBARTON = "Dumbarton Express"
# AC Transit runs Dumbarton Express, and Clipper files its rides there: every
# one charges the transbay fare, minutes from Union City BART or on a Palo Alto
# day. The code doesn't say whether it was the DB or the DB1.
_DUMBARTON_CODE = ("AC Transit", "137")
# The 61 is Marin Transit's, at Marin Transit's fare; Golden Gate Transit, which
# has run some of its buses, has no 61.
_MARIN_61 = ("Golden Gate Transit", "61")


def line_code(op: str, route: str | None) -> tuple[str, str | None]:
    """(operator, line) a ride belongs under, from the ones Clipper gives."""
    key = (op, (route or "").strip().upper())
    if key == _DUMBARTON_CODE:
        return DUMBARTON, None
    if key == _MARIN_61:
        return "Marin Transit", "61"
    return op, _LINE_CODES.get(key, route)


def csv_bus_route(op: str, start_location: str | None) -> str | None:
    """A bus line's code where the CSV gives it as the start ("150", "CX").

    Muni has its own names (``csv_muni_route``); trains and ferries have
    stations.
    """
    code = (start_location or "").strip().upper()
    if op == "Muni" or op in STATION_SYSTEMS:
        return None
    if re.fullmatch(r"[A-Z0-9]{1,4}", code) and code not in NO_LINE:
        return code
    return None


def line_name(op: str, route: str | None) -> str | None:
    """A line's name ('Haight/Noriega' for Muni '7'); "" for a known line
    with no name; None for a code the agency doesn't list."""
    line = lines_by_code().get((op, (route or "").strip().upper()))
    return None if line is None else line.name


def manual_mode(category: str | None) -> tuple[str, str]:
    """(operator, mode) for a hand-entered ride's category or operator label.

    Anything that isn't a ride ("Reload", or an "... Exit" that only closes
    a trip) comes back with an operator the caller will not count.
    """
    label = (category or "").replace(" Entrance", "").strip()
    if label in ("Streetcar", "Historic Streetcar"):  # old names
        label = STREETCAR
    if label in (MUNI_BUS, MUNI_METRO, CABLE_CAR, STREETCAR, "Muni"):
        return "Muni", MUNI_BUS if label == "Muni" else label
    op = operator(label)
    return op, op

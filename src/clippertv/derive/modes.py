"""Operator and mode names, decided in code so they can be tested.

Clipper names an operator differently in each source ("SF Muni" in statements,
"Muni" in the CSV, "WETA" for the ferry), and Muni rows say little about the
vehicle: statements carry a route code, the CSV a line name or nothing useful.
"""

from __future__ import annotations

import re

OPERATORS = {
    "SF Muni": "Muni",
    "Muni": "Muni",
    "Muni Bus": "Muni",
    "Muni Metro": "Muni",
    "Cable Car": "Muni",
    "BART": "BART",
    "Caltrain": "Caltrain",
    "WETA": "Ferry",
    "SF Bay Ferry": "Ferry",
    "Golden Gate Ferry": "Ferry",
    "Ferry": "Ferry",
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
STREETCAR = "Historic Streetcar"  # the F (and the E, when it runs)
CABLE_CAR = "Cable Car"

_METRO_LINES = {"J", "K", "L", "M", "N", "T", "S", "KT"}
_STREETCAR_LINES = {"F", "E"}
_CABLE_CAR_LINES = {"PH", "PM", "C"}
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
    "Union Square/Market St",
    "Yerba Buena/Moscone",
    "4th & Brannan",
}
# Muni's lines: code -> name, from SFMTA's GTFS routes (Dec 2026), spelled the
# way the ride CSV spells them ("Haight/Noriega", not "HAIGHT-NORIEGA").
MUNI_LINES = {
    "1": "California",
    "1X": "California Express",
    "2": "Sutter",
    "5": "Fulton",
    "5R": "Fulton Rapid",
    "6": "Haight/Parnassus",
    "7": "Haight/Noriega",
    "8": "Bayshore",
    "8AX": "Bayshore A Express",
    "8BX": "Bayshore B Express",
    "9": "San Bruno",
    "9R": "San Bruno Rapid",
    "12": "Folsom/Pacific",
    "14": "Mission",
    "14R": "Mission Rapid",
    "15": "Bayview Hunters Point Express",
    "18": "46th Avenue",
    "19": "Polk",
    "21": "Hayes",
    "22": "Fillmore",
    "23": "Monterey",
    "24": "Divisadero",
    "25": "Treasure Island",
    "27": "Bryant",
    "28": "19th Avenue",
    "28R": "19th Avenue Rapid",
    "29": "Sunset",
    "30": "Stockton",
    "31": "Balboa",
    "33": "Ashbury/18th Street",
    "35": "Eureka",
    "36": "Teresita",
    "37": "Corbett",
    "38": "Geary",
    "38R": "Geary Rapid",
    "39": "Coit",
    "43": "Masonic",
    "44": "O'Shaughnessy",
    "45": "Union/Stockton",
    "48": "Quintara/24th Street",
    "49": "Van Ness/Mission",
    "52": "Excelsior",
    "54": "Felton",
    "55": "Dogpatch",
    "56": "Rutland",
    "57": "Parkmerced",
    "58": "Lake Merced",
    "66": "Quintara",
    "67": "Bernal Heights",
    "90": "San Bruno Owl",
    "91": "3rd/19th Avenue Owl",
    "714": "BART Early Bird",
    "E": "Embarcadero",
    "F": "Market & Wharves",
    "J": "Church",
    "K": "Ingleside",
    "L": "Taraval",
    "M": "Ocean View",
    "N": "Judah",
    "T": "Third Street",
    "S": "Shuttle",
    "PH": "Powell/Hyde",
    "PM": "Powell/Mason",
    "C": "California Street",
    "KBUS": "Ingleside Bus",
    "LBUS": "Taraval Bus",
    "MBUS": "Ocean View Bus",
    "NBUS": "Judah Bus",
    "TBUS": "Third Street Bus",
    "LOWL": "Taraval Owl",
    "NOWL": "Judah Owl",
}
# Other spellings of a line's name, for matching only.
_LINE_ALIASES = {"Third": "T"}


def _line_key(name: str) -> str:
    """'Ashbury/18th Street' and 'ASHBURY-18TH ST' both -> 'ashbury 18th st'."""
    words = re.sub(r"[^a-z0-9']+", " ", name.lower()).split()
    short = {"street": "st", "avenue": "ave", "and": "&"}
    return " ".join(short.get(w, w) for w in words)


_LINES_BY_NAME = {
    _line_key(name): code
    for code, name in MUNI_LINES.items()
    # Names the CSV uses for something else: "California" is the 1 bus, not
    # the cable car, and "Embarcadero" the subway station, not the E line.
    if code not in ("C", "E")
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


# Operators whose rides have two ends (tap in, tap out) and no line.
STATION_SYSTEMS = {"BART", "Caltrain", "Ferry", "SMART"}
# Route codes that name no line (statements' catch-alls).
NO_LINE = {"", "MTANONE", "NONE", "NBUS", "FERRY", "9999", "LOC"}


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


def muni_line_name(route: str | None) -> str | None:
    """'Haight/Noriega' for route '7'; None for a code that is not a line."""
    return MUNI_LINES.get((route or "").strip().upper())


def manual_mode(category: str | None) -> tuple[str, str]:
    """(operator, mode) for a hand-entered ride's category or operator label.

    Anything that isn't a ride ("Reload", or an "... Exit" that only closes
    a trip) comes back with an operator the caller will not count.
    """
    label = (category or "").replace(" Entrance", "").strip()
    if label == "Streetcar":  # the old name
        label = STREETCAR
    if label in (MUNI_BUS, MUNI_METRO, CABLE_CAR, STREETCAR, "Muni"):
        return "Muni", MUNI_BUS if label == "Muni" else label
    op = operator(label)
    return op, op

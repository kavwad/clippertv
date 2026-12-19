"""Operator and mode names, decided in code so they can be tested.

Clipper names an operator differently in each source ("SF Muni" in statements,
"Muni" in the CSV, "WETA" for the ferry), and Muni rows say little about the
vehicle: statements carry a route code, the CSV a line name or nothing useful.
"""

from __future__ import annotations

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

MUNI_BUS = "Muni Bus"
MUNI_METRO = "Muni Metro"
STREETCAR = "Streetcar"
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
# The CSV's START LOCATION for Muni is usually the line's name.
CSV_LINE_NAMES = {
    "Judah": "N",
    "Taraval": "L",
    "Ingleside": "K",
    "Ocean View": "M",
    "Third": "T",
    "Third Street": "T",
    "Church": "J",
    "Market & Wharves": "F",
    "Powell/Hyde": "PH",
    "Powell/Mason": "PM",
}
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
    """The line code behind a CSV Muni START LOCATION, when it names a line."""
    return CSV_LINE_NAMES.get((start_location or "").strip())


def manual_mode(category: str | None) -> tuple[str, str]:
    """(operator, mode) for a hand-entered ride's category or operator label.

    Anything that isn't a ride ("Reload", or an "... Exit" that only closes
    a trip) comes back with an operator the caller will not count.
    """
    label = (category or "").replace(" Entrance", "").strip()
    if label in (MUNI_BUS, MUNI_METRO, CABLE_CAR, STREETCAR, "Muni"):
        return "Muni", MUNI_BUS if label == "Muni" else label
    op = operator(label)
    return op, op

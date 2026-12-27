"""Clipper location strings against the checked-in station files."""

from datetime import date

import pytest

from clippertv.stations.aliases import ALIASES, Resolver, normalize
from clippertv.stations.gtfs import Station
from clippertv.stations.reference import read_distances, read_stations


@pytest.fixture(scope="module")
def resolver():
    return Resolver(read_stations())


# Every spelling the statements, monthly statements and ride CSV used up to
# Dec 2026 for BART, Caltrain and ferry rides.
SEEN = {
    "BART": {
        "12th Street / Oakland City Cen": "bart:12TH",
        "Oakland City Center 12th St": "bart:12TH",
        "Oakland City Center 12th St (BART)": "bart:12TH",
        "16th St Mission": "bart:16TH",
        "16th Street / Mission": "bart:16TH",
        "19th St Oakland": "bart:19TH",
        "19th St Oakland (BART)": "bart:19TH",
        "24th St Mission": "bart:24TH",
        "24th Street / Mission": "bart:24TH",
        "Ashby": "bart:ASHB",
        "Balboa Park": "bart:BALB",
        "Civic Center": "bart:CIVC",
        "Civic Center (BART)": "bart:CIVC",
        "Downtown Berkeley": "bart:DBRK",
        "El Cerrito Plaza": "bart:PLZA",
        "Embarcadero": "bart:EMBR",
        "Embarcadero (BART)": "bart:EMBR",
        "Fremont": "bart:FRMT",
        "Fruitvale": "bart:FTVL",
        "Glen Park": "bart:GLEN",
        "Hayward": "bart:HAYW",
        "Lake Merritt": "bart:LAKE",
        "Lake Merritt (BART)": "bart:LAKE",
        "MacArthur": "bart:MCAR",
        "Millbrae": "bart:MLBR",
        "Millbrae (BART)": "bart:MLBR",
        "Montgomery": "bart:MONT",
        "Montgomery (BART)": "bart:MONT",
        "North Berkeley": "bart:NBRK",
        "OAC Coliseum": "bart:COLS",
        "Oakland International Airport": "bart:OAKL",
        "Powell": "bart:POWL",
        "Powell St (BART)": "bart:POWL",
        "Richmond": "bart:RICH",
        "Rockridge": "bart:ROCK",
        "SFO Airport": "bart:SFIA",
        "San Francisco Airport": "bart:SFIA",
        "San Bruno": "bart:SBRN",
        "San Bruno (BART)": "bart:SBRN",
        "Union City": "bart:UCTY",
        "West Oakland": "bart:WOAK",
    },
    "Caltrain": {
        "4th and King (Caltrain)": "caltrain:san_francisco",
        "San Francisco Caltrain": "caltrain:san_francisco",
        "22nd Street": "caltrain:22nd_street",
        "22nd Street Caltrain": "caltrain:22nd_street",
        "Broadway": "caltrain:broadway",
        "Broadway Caltrain": "caltrain:broadway",
        "Burlingame": "caltrain:burlingame",
        "California Ave": "caltrain:california_ave",
        "California Ave Caltrain": "caltrain:california_ave",
        "Hayward Park Caltrain": "caltrain:hayward_park",
        "Hillsdale": "caltrain:hillsdale",
        "Hillsdale Caltrain": "caltrain:hillsdale",
        "Lawrence Caltrain": "caltrain:lawrence",
        "Menlo Park": "caltrain:menlo_park",
        "Menlo Park Caltrain": "caltrain:menlo_park",
        "Millbrae (Caltrain)": "caltrain:place_MLBR",
        "Millbrae Caltrain": "caltrain:place_MLBR",
        "Mountain View": "caltrain:mountain_view",
        "Mountain View Caltrain": "caltrain:mountain_view",
        "Palo Alto": "caltrain:palo_alto",
        "Palo Alto Caltrain": "caltrain:palo_alto",
        "Redwood City": "caltrain:redwood_city",
        "Redwood City Caltrain": "caltrain:redwood_city",
        "San Carlos": "caltrain:san_carlos",
        "San Carlos Caltrain": "caltrain:san_carlos",
        "San Mateo": "caltrain:san_mateo",
        "Sunnyvale": "caltrain:sunnyvale",
    },
    "SF Bay Ferry": {
        "Alameda-Main St.": "sfbayferry:7208",
        "Main Street Alameda Ferry Term": "sfbayferry:7208",
        "Ferry Building /Downtown SF": "sfbayferry:7201",
        "Ferry Building/Downtown SF": "sfbayferry:7201",
        "San Francisco Ferry Building": "sfbayferry:7201",
        "Oakland": "sfbayferry:7209",
        "Oakland Ferry Terminal": "sfbayferry:7209",
        "Richmond": "sfbayferry:7211",
        "Richmond Ferry Terminal": "sfbayferry:7211",
        "Seaplane Lagoon": "sfbayferry:7207",
        "Vallejo": "sfbayferry:7212",
        "Vallejo Ferry Terminal": "sfbayferry:7212",
        "Mare Island": "sfbayferry:7213",
        "Mare Island Ferry Terminal": "sfbayferry:7213",
    },
    "Treasure Island Ferry": {
        "Ferry Building/Downtown SF": "sfbayferry:7201",
        "Treasure Island": "tiferry:terminal",
    },
    "Golden Gate Ferry": {
        "Angel Island (GGF)": "ggferry:AIFT",
        "Angel Island": "ggferry:AIFT",
        "Larkspur (GGF)": "ggferry:LFT",
        "Larkspur Ferry Dock": "ggferry:LFT",
        "SF Ferry (GGF)": "ggferry:SFFT",
        "San Francisco Ferry Dock": "ggferry:SFFT",
    },
}


@pytest.mark.parametrize(
    ("operator", "location", "station_id"),
    [(op, loc, sid) for op, names in SEEN.items() for loc, sid in names.items()],
)
def test_every_spelling_seen_so_far_finds_its_station(
    resolver, operator, location, station_id
):
    assert resolver.station(operator, location) == station_id


def test_every_alias_points_at_a_station_in_the_files(resolver):
    missing = [
        (op, loc, sid)
        for op, names in ALIASES.items()
        for loc, sid in names.items()
        if sid not in resolver.ids
    ]
    assert missing == []


def test_the_same_name_on_another_operator_is_another_station(resolver):
    assert resolver.station("BART", "Richmond") == "bart:RICH"
    assert resolver.station("SF Bay Ferry", "Richmond") == "sfbayferry:7211"
    assert resolver.station("Caltrain", "Millbrae") == "caltrain:place_MLBR"


def test_buses_and_unknown_places_have_no_station(resolver):
    assert resolver.station("Muni", "Civic Center (Muni)") is None
    assert resolver.station("AC Transit", "Ashby") is None
    assert resolver.station("BART", "Nowhere") is None
    assert resolver.station("BART", None) is None
    assert resolver.station("BART", "") is None


def test_a_name_two_stations_share_is_not_guessed():
    twins = [
        Station("a:1", "SF Bay Ferry", "Pier 1", 0, 0, "1"),
        Station("b:1", "Treasure Island Ferry", "Pier 1", 0, 0, "1"),
    ]
    assert Resolver(twins).station("Treasure Island Ferry", "Pier 1") is None


def test_golden_gate_route_code_names_the_end(resolver):
    assert resolver.pair("Golden Gate Ferry", "Larkspur (GGF)", None, "L-SF") == (
        "ggferry:LFT",
        "ggferry:SFFT",
    )
    assert resolver.pair("Golden Gate Ferry", "SF Ferry (GGF)", None, "SF-A") == (
        "ggferry:SFFT",
        "ggferry:AIFT",
    )
    # A code that doesn't start where the rider tapped is ignored.
    assert resolver.pair("Golden Gate Ferry", "Larkspur (GGF)", None, "SF-A") == (
        "ggferry:LFT",
        None,
    )
    # Only Golden Gate's codes name an end.
    assert resolver.pair("SF Bay Ferry", "Oakland", None, "L-SF") == (
        "sfbayferry:7209",
        None,
    )


@pytest.mark.parametrize(
    ("location", "fare", "day", "ends"),
    [
        # Every boat has San Francisco at one end.
        ("Larkspur Ferry Dock", 8.75, "2023-09-01", ("LFT", "SFFT")),
        ("Angel Island", 1.0, "2025-04-01", ("AIFT", "SFFT")),
        ("San Francisco - Sausalito", 8.5, "2026-11-01", ("SFFT", "SFT")),
        # From there, some fares are only one route's, that year.
        ("San Francisco Ferry Dock", 9.5, "2026-11-01", ("SFFT", "LFT")),
        ("San Francisco Ferry Dock", 9.75, "2026-06-30", ("SFFT", "AIFT")),
        ("San Francisco Ferry Dock", 9.5, "2026-06-30", ("SFFT", None)),
        ("San Francisco Ferry Dock", 9.5, "2025-04-01", ("SFFT", None)),
        ("San Francisco Ferry Dock", 9.5, "2027-07-01", ("SFFT", None)),
        # Sausalito or Tiburon.
        ("San Francisco Ferry Dock", 8.5, "2026-11-01", ("SFFT", None)),
        ("San Francisco - Nowhere", 9.5, "2026-11-01", (None, None)),
        ("Nowhere", 9.5, "2026-11-01", (None, None)),
    ],
)
def test_golden_gate_ends_without_a_code(resolver, location, fare, day, ends):
    assert resolver.pair(
        "Golden Gate Ferry", location, None, None, fare, date.fromisoformat(day)
    ) == tuple(e and f"ggferry:{e}" for e in ends)


def test_ferries_keep_to_their_own_terminals(resolver):
    assert resolver.station("Golden Gate Ferry", "Oakland") is None
    assert resolver.station("SF Bay Ferry", "Larkspur (GGF)") is None
    assert resolver.pair(
        "Treasure Island Ferry", "Ferry Building/Downtown SF", "Treasure Island"
    ) == ("sfbayferry:7201", "tiferry:terminal")


def test_normalize():
    assert normalize("Civic Center (BART)") == "civic center"
    assert normalize("San Francisco Caltrain Station") == "san francisco"
    assert normalize("16th Street / Mission") == "16th st mission"
    assert normalize("California Avenue Station") == "california ave"


def test_checked_in_distances_are_sane():
    stations = {s.station_id: s for s in read_stations()}
    pairs = {(d.from_id, d.to_id): d for d in read_distances()}
    for d in pairs.values():
        assert d.from_id in stations and d.to_id in stations
        assert d.from_id <= d.to_id
        if d.route_km is not None:
            assert d.route_km >= d.straight_km - 0.001
    # Every BART and Caltrain pair is connected by service. (Not every ferry
    # pair: the Oakland-Alameda water shuttle doesn't reach San Francisco.)
    for (a, b), d in pairs.items():
        system = a.split(":")[0]
        if system == b.split(":")[0] and system in ("bart", "caltrain"):
            assert d.route_km is not None, (a, b)
    # San Francisco to Palo Alto is about 30 miles of track.
    sf_pa = pairs[("caltrain:palo_alto", "caltrain:san_francisco")]
    assert 45 < sf_pa.route_km < 52

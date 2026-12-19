"""Published fares: parsing GTFS fare rules, dated snapshots and lookups."""

from datetime import date

import pytest

from clippertv.stations.fares import (
    FareTable,
    add_snapshot,
    charged_matches,
)
from clippertv.stations.gtfs import Fare, GtfsFeed, read_fares
from clippertv.stations.reference import ListFare, read_list_fares, read_stations
from tests.stations.test_gtfs import feed

# Two routes: A-B-C (zones 1, 1, 2) and the express route X from A to C.
FEED = {
    "stops.txt": """
stop_id,stop_name,stop_lat,stop_lon,location_type,parent_station,zone_id
A,Alpha,37.80,-122.40,1,,
A-1,Alpha platform,37.80,-122.40,0,A,Z1
B,Bravo,37.80,-122.30,0,,Z1
C,Charlie,37.80,-122.20,0,,Z2
""",
    "routes.txt": """
route_id,route_type
LOCAL,4
X,4
""",
    "trips.txt": """
route_id,trip_id,shape_id
LOCAL,t1,
LOCAL,t2,
X,t3,
""",
    "stop_times.txt": """
trip_id,stop_id,stop_sequence
t1,A-1,1
t1,B,2
t1,C,3
t2,C,1
t2,B,2
t2,A-1,3
t3,A-1,1
t3,C,2
""",
    "fare_attributes.txt": """
fare_id,price,currency_type,payment_method,transfers
inzone,2.00,USD,1,
across,3.50,USD,1,
express,9.00,USD,1,
cheap_x,3.00,USD,1,
""",
    "fare_rules.txt": """
fare_id,route_id,origin_id,destination_id,contains_id
inzone,,Z1,Z1,
across,,Z1,Z2,
across,,Z2,Z1,
express,X,,,
cheap_x,X,Z2,,
""",
    "feed_info.txt": """
feed_publisher_name,feed_start_date
Test,20260112
""",
}


@pytest.fixture
def fares():
    parsed = GtfsFeed(feed(FEED), ("4",))
    return {(f.from_id, f.to_id): f.price for f in read_fares(parsed, prefix="t")}


def test_zone_fares_use_the_parent_station_zone(fares):
    assert fares[("t:A", "t:B")] == 2.00
    assert fares[("t:A", "t:A")] == 2.00
    assert fares[("t:B", "t:C")] == 3.50


def test_the_cheapest_applicable_fare_wins(fares):
    # A to C matches "across" (3.50) and the express route (9.00).
    assert fares[("t:A", "t:C")] == 3.50
    # cheap_x (route X from zone Z2) would be cheaper, but route X only runs
    # A to C, so it can't price a ride from C.
    assert fares[("t:C", "t:A")] == 3.50


def test_a_route_rule_needs_a_route_running_that_way():
    no_zones = {**FEED, "fare_rules.txt": "fare_id,route_id\nexpress,X\n"}
    parsed = GtfsFeed(feed(no_zones), ("4",))
    got = {(f.from_id, f.to_id): f.price for f in read_fares(parsed, prefix="t")}
    assert got[("t:A", "t:C")] == 9.00
    assert ("t:C", "t:A") not in got
    assert ("t:A", "t:B") not in got


def test_feed_start_date():
    assert GtfsFeed(feed(FEED), ("4",)).feed_start() == "2026-01-12"


def _snap(day, price, pairs=(("t:A", "t:B"),)):
    return [ListFare("T", day, a, b, price) for a, b in pairs]


def test_a_snapshot_is_added_only_when_prices_change():
    existing = _snap("2026-01-01", 2.0)
    same = [Fare("t:A", "t:B", 2.0)]
    assert add_snapshot(existing, "T", "2026-06-01", same) == (existing, False)

    dearer = [Fare("t:A", "t:B", 2.25)]
    fares, added = add_snapshot(existing, "T", "2026-06-01", dearer)
    assert added
    assert fares[-1] == ListFare("T", "2026-06-01", "t:A", "t:B", 2.25)


def test_a_new_snapshot_must_be_dated_after_the_last():
    with pytest.raises(ValueError, match="not after"):
        add_snapshot(
            _snap("2026-06-01", 2.0), "T", "2026-01-01", [Fare("t:A", "t:B", 3.0)]
        )


def test_lookups_follow_the_snapshot_in_force_that_day():
    two = ("t:A", "t:B"), ("t:A", "t:C")
    table = FareTable(_snap("2025-01-01", 2.0, two) + _snap("2026-01-01", 2.5, two[:1]))
    assert table.price("t:A", "t:B", date(2024, 12, 31)) is None  # before any
    assert table.price("t:A", "t:B", date(2025, 7, 1)) == 2.0
    assert table.price("t:A", "t:B", date(2026, 1, 1)) == 2.5
    # A pair the newer snapshot dropped (a closed stop) has no fare after it.
    assert table.price("t:A", "t:C", date(2025, 7, 1)) == 2.0
    assert table.price("t:A", "t:C", date(2026, 7, 1)) is None
    assert table.price(None, "t:B", date(2026, 7, 1)) is None


@pytest.mark.parametrize(
    ("charged", "listed", "operator", "ok"),
    [
        (4.50, 4.50, "BART", True),
        (4.2188, 4.50, "BART", True),  # BART high-value-discount purse: 60/64
        (1.65, 4.50, "BART", True),  # $2.85 transfer credit
        (2.1094, 5.10, "BART", True),  # both
        (4.25, 4.50, "BART", False),
        (1.15, 4.00, "Caltrain", True),  # transfer credit applies anywhere
        (3.75, 4.00, "Caltrain", False),  # the HVD purse is BART's alone
    ],
)
def test_charged_matches(charged, listed, operator, ok):
    assert charged_matches(charged, listed, operator) is ok


def test_checked_in_fares_are_sane():
    stations = {s.station_id for s in read_stations()}
    table = FareTable(read_list_fares())
    fares = read_list_fares()
    assert fares
    for f in fares:
        assert f.from_id in stations and f.to_id in stations
        assert 0 <= f.price < 25
    # Spot checks against fares charged in 2026.
    on = date(2026, 12, 1)
    assert table.price("bart:CIVC", "bart:12TH", on) == 4.50
    assert table.price("caltrain:palo_alto", "caltrain:san_francisco", on) == 8.50
    assert table.price("sfbayferry:7209", "sfbayferry:7201", on) == 5.10

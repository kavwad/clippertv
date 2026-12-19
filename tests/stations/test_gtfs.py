"""Stations and distances from a small made-up GTFS feed."""

import io
import json
import zipfile

import pytest

from clippertv.stations.gtfs import distances, haversine_km, read_gbfs, read_gtfs


def feed(files: dict[str, str]) -> zipfile.ZipFile:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text.strip() + "\n")
    buf.seek(0)
    return zipfile.ZipFile(buf)


# A-B-C on one line, C-D on another. The A-B shape detours north, so riding
# A to B is longer than the straight line. Stop X is only on a bus route.
GTFS = {
    "stops.txt": """
stop_id,stop_name,stop_lat,stop_lon,location_type,parent_station
A,Alpha,37.80,-122.40,1,
A-1,Alpha platform 1,37.8001,-122.4001,0,A
A-2,Alpha platform 2,37.7999,-122.3999,0,A
B,Bravo,37.80,-122.30,1,
B-1,Bravo platform,37.80,-122.30,0,B
C,Charlie,37.80,-122.20,0,
D,Delta,37.70,-122.20,0,
X,Bus stop,37.75,-122.25,0,
""",
    "routes.txt": """
route_id,route_type
R1,1
R2,1
BUS,3
""",
    "trips.txt": """
route_id,trip_id,shape_id
R1,t1,s1
R1,t2,s1
R2,t3,
BUS,t4,
""",
    "stop_times.txt": """
trip_id,stop_id,stop_sequence
t1,A-1,1
t1,B-1,2
t1,C,3
t2,C,1
t2,B-1,2
t2,A-2,3
t3,C,1
t3,D,2
t4,C,1
t4,X,2
""",
    "shapes.txt": """
shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence
s1,37.80,-122.40,1
s1,37.85,-122.35,2
s1,37.80,-122.30,3
s1,37.80,-122.20,4
""",
}


@pytest.fixture
def parsed():
    return read_gtfs(feed(GTFS), prefix="t", system="Test", route_types=("1",))


def test_platforms_fold_into_their_station_and_buses_are_left_out(parsed):
    stations, _ = parsed
    assert [s.station_id for s in stations] == ["t:A", "t:B", "t:C", "t:D"]
    alpha = stations[0]
    assert (alpha.name, alpha.lat, alpha.lon, alpha.system) == (
        "Alpha",
        37.80,
        -122.40,
        "Test",
    )


def test_hops_follow_the_shape_and_fall_back_to_a_straight_line(parsed):
    _, hops = parsed
    assert set(hops) == {("t:A", "t:B"), ("t:B", "t:C"), ("t:C", "t:D")}
    straight_ab = haversine_km(37.80, -122.40, 37.80, -122.30)
    assert hops[("t:A", "t:B")] > straight_ab * 1.2  # the northern detour
    assert hops[("t:B", "t:C")] == pytest.approx(
        haversine_km(37.80, -122.30, 37.80, -122.20), rel=0.01
    )
    assert hops[("t:C", "t:D")] == pytest.approx(
        haversine_km(37.80, -122.20, 37.70, -122.20)
    )


def test_distances_cover_every_pair_and_ride_through_transfers(parsed):
    stations, hops = parsed
    pairs = {(d.from_id, d.to_id): d for d in distances(stations, hops)}
    assert len(pairs) == 4 * 5 // 2  # every pair, plus each station with itself
    assert pairs[("t:A", "t:A")].route_km == 0
    a_to_d = pairs[("t:A", "t:D")]
    expected = hops[("t:A", "t:B")] + hops[("t:B", "t:C")] + hops[("t:C", "t:D")]
    assert a_to_d.route_km == pytest.approx(expected, abs=0.001)
    assert a_to_d.route_km >= a_to_d.straight_km


def test_stations_with_no_service_between_them_have_no_route_distance(parsed):
    stations, _ = parsed
    pairs = {(d.from_id, d.to_id): d for d in distances(stations, {})}
    assert pairs[("t:A", "t:B")].route_km is None
    assert pairs[("t:A", "t:B")].straight_km > 8


def test_bay_wheels_stations_from_gbfs():
    doc = {
        "data": {
            "stations": [
                {
                    "station_id": "uuid-2",
                    "name": " Civic Center BART ",
                    "short_name": "SF-I25",
                    "lat": 37.7810741,
                    "lon": -122.4117381,
                },
                {"station_id": "uuid-1", "name": "Virtual", "lat": 37.7, "lon": -122.5},
            ]
        }
    }
    stations = read_gbfs(json.dumps(doc).encode(), prefix="bw", system="Bay Wheels")
    assert [(s.station_id, s.name, s.source_id) for s in stations] == [
        ("bw:uuid-1", "Virtual", "uuid-1"),
        ("bw:uuid-2", "Civic Center BART", "SF-I25"),
    ]
    assert stations[1].lat == 37.781074

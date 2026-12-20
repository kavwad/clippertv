"""Stations a feed stops listing stay in the file, inactive."""

from clippertv.analytics import routes
from clippertv.stations.gtfs import Station
from clippertv.stations.reference import read_stations, write_stations
from clippertv.stations.refresh import keep_retired


def _st(sid: str, active: bool = True) -> Station:
    return Station(sid, "Bay Wheels", sid, 37.7, -122.4, sid, active)


def test_a_dropped_station_is_kept_inactive_and_one_that_returns_is_active():
    before = [_st("baywheels:a"), _st("baywheels:b"), _st("baywheels:c", False)]
    fresh = [_st("baywheels:a"), _st("baywheels:c")]
    stations, gone = keep_retired(fresh, before)
    assert gone == {"baywheels:b"}
    assert {s.station_id: s.active for s in stations} == {
        "baywheels:a": True,
        "baywheels:b": False,
        "baywheels:c": True,
    }


def test_active_round_trips_and_old_files_read_as_active(tmp_path):
    path = tmp_path / "stations.csv"
    write_stations([_st("baywheels:a"), _st("baywheels:b", False)], path)
    assert [s.active for s in read_stations(path)] == [True, False]
    path.write_text(
        "station_id,system,name,lat,lon,source_id\n"
        "baywheels:a,Bay Wheels,A,37.7,-122.4,a\n"
    )
    assert read_stations(path)[0].active is True


def test_docks_total_counts_active_docks_plus_retired_ones_ridden(monkeypatch):
    names = {"baywheels:a": "A", "baywheels:b": "B", "baywheels:gone": "Gone"}
    monkeypatch.setattr(routes, "_stations", lambda: names)
    monkeypatch.setattr(
        routes, "_active_stations", lambda: frozenset({"baywheels:a", "baywheels:b"})
    )
    (docks,) = routes._collections({}, {"Lyft Bike": {"baywheels:a"}})
    assert (docks.seen, docks.total) == (1, 2)
    (docks,) = routes._collections({}, {"Lyft Bike": {"baywheels:a", "baywheels:gone"}})
    assert (docks.seen, docks.total) == (2, 3)

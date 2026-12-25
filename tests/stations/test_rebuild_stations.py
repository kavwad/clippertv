"""The rebuild copies the station files in and tags boardings with stations."""

import libsql

from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.derive.rebuild import rebuild
from clippertv.stations.reference import (
    read_distances,
    read_list_fares,
    read_stations,
)


def _db() -> Database:
    conn = libsql.connect(":memory:")
    migrate(conn)
    return Database(lambda: conn)


def _ride(db, trip_id, when, op, start, end, fare=3.0):
    db.execute(
        "INSERT INTO raw_csv (trip_id, account_number, start_datetime,"
        " end_datetime, start_location, end_location, fare, operator)"
        " VALUES (?, '100000000001', ?, ?, ?, ?, ?, ?)",
        [trip_id, when, when, start, end, fare, op],
    )


def test_boardings_join_to_their_stations_and_distance():
    db = _db()
    _ride(db, "1", "2026-03-02T08:00:00", "BART", "Civic Center", "MacArthur")
    _ride(db, "2", "2026-03-02T18:00:00", "Caltrain", "Palo Alto Caltrain", None)
    _ride(db, "3", "2026-03-03T09:00:00", "Muni", "Judah", None, 2.5)
    db.conn.commit()

    rebuild(db)

    rows = db.execute(
        "SELECT b.operator, b.station_id, b.end_station_id, d.route_km,"
        " s.name, b.list_fare FROM boardings b"
        " LEFT JOIN stations s ON s.station_id = b.station_id"
        " LEFT JOIN station_distances d"
        "   ON d.from_id = b.station_id AND d.to_id = b.end_station_id"
        " ORDER BY b.ts"
    ).fetchall()
    bart, caltrain, muni = rows
    assert bart[:3] == ("BART", "bart:CIVC", "bart:MCAR")
    assert 15 < bart[3] < 18
    assert bart[4] == "Civic Center / UN Plaza"
    assert bart[5] == 4.80  # BART's 2026 fare, Civic Center to MacArthur
    assert caltrain[:4] == ("Caltrain", "caltrain:palo_alto", None, None)
    assert caltrain[5] is None  # no exit, so no fare
    assert muni[:3] == ("Muni", None, None)


def test_rides_before_the_first_fare_snapshot_have_no_list_fare():
    db = _db()
    _ride(db, "1", "2019-03-02T08:00:00", "BART", "Civic Center", "MacArthur")
    db.conn.commit()
    rebuild(db)
    assert db.execute("SELECT list_fare FROM boardings").fetchone()[0] is None


def test_stations_tables_match_the_files_and_hold_both_directions():
    db = _db()
    rebuild(db)
    rebuild(db)  # a second rebuild replaces, never duplicates

    assert db.execute("SELECT COUNT(*) FROM fares").fetchone()[0] == len(
        read_list_fares()
    )
    files = read_distances()
    one_way = sum(d.from_id != d.to_id for d in files)
    to_self = len(files) - one_way
    assert db.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == len(
        read_stations()
    )
    assert (
        db.execute("SELECT COUNT(*) FROM station_distances").fetchone()[0]
        == 2 * one_way + to_self
    )
    there, back = (
        db.execute(
            "SELECT route_km FROM station_distances WHERE from_id = ? AND to_id = ?",
            pair,
        ).fetchone()[0]
        for pair in (
            ("bart:CIVC", "bart:SFIA"),
            ("bart:SFIA", "bart:CIVC"),
        )
    )
    assert there == back


def test_a_rebuild_writes_only_what_changed():
    db = _db()
    _ride(db, "1", "2026-03-02T08:00:00", "BART", "Civic Center", "MacArthur")
    _ride(db, "2", "2026-03-04T08:00:00", "BART", "Civic Center", "MacArthur")
    db.conn.commit()
    rebuild(db)

    def ids():
        return dict(db.execute("SELECT source_ref, id FROM boardings").fetchall())

    before = ids()
    changes = "SELECT total_changes()"
    start = db.execute(changes).fetchone()[0]
    rebuild(db)
    # Only the line in rebuild_log.
    assert db.execute(changes).fetchone()[0] - start == 1
    assert ids() == before

    # An older ride: its boarding, and its month's total replaced.
    _ride(db, "3", "2026-03-01T08:00:00", "BART", "Civic Center", "MacArthur")
    db.conn.commit()
    start = db.execute(changes).fetchone()[0]
    rebuild(db)
    assert db.execute(changes).fetchone()[0] - start == 1 + 2 + 1
    assert before.items() <= ids().items()

    # A stray row and a wrong price in the station tables are put right.
    db.execute("INSERT INTO stations VALUES ('x', 'X', 'x', 0, 0, 'x')")
    db.execute("UPDATE fares SET price = 99 WHERE from_id = 'bart:CIVC'")
    db.conn.commit()
    rebuild(db)
    assert (
        db.execute(
            "SELECT (SELECT COUNT(*) FROM stations WHERE station_id = 'x')"
            " + (SELECT COUNT(*) FROM fares WHERE price = 99)"
        ).fetchone()[0]
        == 0
    )

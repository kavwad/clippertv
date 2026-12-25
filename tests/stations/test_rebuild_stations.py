"""The rebuild tags boardings with their stations and fares."""

import libsql

from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.derive.rebuild import rebuild
from clippertv.stations.refresh import check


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


def test_boardings_get_their_stations_and_fare(monkeypatch, capsys):
    db = _db()
    _ride(db, "1", "2026-03-02T08:00:00", "BART", "Civic Center", "MacArthur")
    _ride(db, "2", "2026-03-02T18:00:00", "Caltrain", "Palo Alto Caltrain", None)
    _ride(db, "3", "2026-03-03T09:00:00", "Muni", "Judah", None, 2.5)
    db.conn.commit()

    rebuild(db)

    bart, caltrain, muni = db.execute(
        "SELECT operator, station_id, end_station_id, list_fare FROM boardings"
        " ORDER BY ts"
    ).fetchall()
    # BART's 2026 fare, Civic Center to MacArthur.
    assert bart == ("BART", "bart:CIVC", "bart:MCAR", 4.80)
    assert caltrain == ("Caltrain", "caltrain:palo_alto", None, None)  # no exit
    assert muni == ("Muni", None, None, None)

    monkeypatch.setattr("clippertv.data.db.get_database", lambda: db)
    check()
    out = capsys.readouterr().out
    assert "BART: 1/1 tapped boardings have a route distance" in out
    assert "Caltrain: 0/1 tapped boardings have a route distance" in out


def test_rides_before_the_first_fare_snapshot_have_no_list_fare():
    db = _db()
    _ride(db, "1", "2019-03-02T08:00:00", "BART", "Civic Center", "MacArthur")
    db.conn.commit()
    rebuild(db)
    assert db.execute("SELECT list_fare FROM boardings").fetchone()[0] is None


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

    # A stray row and a wrong fare are put right.
    db.execute(
        "INSERT INTO monthly_totals VALUES ('x', '2026-03', 'BART', 1, 1, 1, 0, 0)"
    )
    db.execute("UPDATE boardings SET fare = 99 WHERE source_ref = '1'")
    db.conn.commit()
    rebuild(db)
    assert db.execute("SELECT SUM(fare) FROM boardings").fetchone()[0] == 9.0
    assert db.execute("SELECT COUNT(*) FROM monthly_totals").fetchone()[0] == 1
